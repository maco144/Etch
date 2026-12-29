// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { decrypt, importKey } from "../lib/crypto";
import { sha256 } from "../lib/hash";
import Send from "./Send";
import { pdfFile, renderAt } from "./testkit";

const api = vi.hoisted(() => ({ uploadDocument: vi.fn(), stampEvent: vi.fn() }));
vi.mock("../lib/etch", async (orig) => ({ ...(await orig<typeof import("../lib/etch")>()), ...api }));

const drop = (file: File) => fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [file] } });

beforeEach(() => {
  api.uploadDocument.mockResolvedValue({ document_id: "doc-1", write_token: "wt-1" });
  api.stampEvent.mockResolvedValue({ id: "rec-0" });
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("Send", () => {
  it("uploads only ciphertext, stamps the plaintext hash as event 0, and shows a link carrying the key", async () => {
    renderAt("/send", [{ path: "/send", element: <Send /> }]);
    const file = pdfFile("contract.pdf", "%PDF-1.7 the real contract");
    drop(file);
    await screen.findByText("Ready to share");

    const ciphertext = new Uint8Array(api.uploadDocument.mock.calls[0][0] as ArrayBuffer);
    const plaintext = new Uint8Array(await file.arrayBuffer());
    expect(new TextDecoder().decode(ciphertext)).not.toContain("the real contract");

    expect(api.stampEvent).toHaveBeenCalledWith(
      expect.objectContaining({
        document_id: "doc-1",
        event_type: "uploaded",
        event_index: 0,
        parent_hash: null,
        document_hash: await sha256(plaintext),
      }),
    );

    const link = screen.getByText(/\/sign\/doc-1#/).textContent!;
    const fragment = new URLSearchParams(link.split("#")[1]);
    expect(fragment.get("wt")).toBe("wt-1");
    // The key in the link opens exactly what was uploaded.
    const opened = await decrypt(ciphertext, await importKey(fragment.get("key")!));
    expect(Array.from(opened)).toEqual(Array.from(plaintext));
  });

  it("refuses a file that is not a PDF without uploading anything", async () => {
    renderAt("/send", [{ path: "/send", element: <Send /> }]);
    drop(new File(["hello"], "notes.txt", { type: "text/plain" }));
    await screen.findByText("Only PDFs are supported.");
    expect(api.uploadDocument).not.toHaveBeenCalled();
  });

  it("shows the server's error and lets the sender try again", async () => {
    api.uploadDocument.mockRejectedValueOnce(new Error("Rate limit: max 30 new documents per IP per hour"));
    renderAt("/send", [{ path: "/send", element: <Send /> }]);
    drop(pdfFile());
    await screen.findByText(/Rate limit/);
    expect(api.stampEvent).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByText("Drop the PDF to send")).toBeTruthy());
  });
});
