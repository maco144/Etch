// @vitest-environment jsdom
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { encrypt, generateKey } from "../lib/crypto";
import type { AssentReceipt } from "../lib/etch";
import { stagePending } from "../lib/handoff";
import { sha256 } from "../lib/hash";
import Sign from "./Sign";
import { letterPage, renderAt } from "./testkit";

const api = vi.hoisted(() => ({
  stampEvent: vi.fn(),
  fetchDocumentChain: vi.fn(),
  downloadDocument: vi.fn(),
  replaceDocument: vi.fn(),
  fetchEmailHash: vi.fn(),
}));
vi.mock("../lib/etch", async (orig) => ({ ...(await orig<typeof import("../lib/etch")>()), ...api }));
// A passkey prompt needs a real authenticator; this one answers at once.
vi.mock("../lib/signatures", async (orig) => ({
  ...(await orig<typeof import("../lib/signatures")>()),
  signWithPasskey: vi.fn(async () => ({
    mode: "webauthn",
    passkey: { credentialId: "cred-1" },
    proof: { signature: "sig" },
  })),
}));
vi.mock("../lib/detectFields", async (orig) => ({
  ...(await orig<typeof import("../lib/detectFields")>()),
  detectFields: vi.fn(async () => ({ fields: [] })),
}));
// PDF.js needs a real canvas; the browser test covers rendering. This stub reports one page and
// turns a click on it into a click 20% across, halfway down.
vi.mock("../components/PdfViewer", () => ({
  default: function PdfViewer(props: {
    onDocumentReady: (d: { numPages: number; pages: Map<number, unknown>; doc: unknown }) => void;
    onPageClick?: (page: number, x: number, y: number) => void;
    renderOverlays: (p: unknown) => React.ReactNode;
  }) {
    const page = letterPage();
    useEffect(() => props.onDocumentReady({ numPages: 1, pages: new Map([[1, page]]), doc: {} }), []); // eslint-disable-line
    return (
      <div>
        <button type="button" onClick={() => props.onPageClick?.(1, 0.2, 0.5)}>
          page 1
        </button>
        {props.renderOverlays(page)}
      </div>
    );
  },
}));

const PDF = new TextEncoder().encode("%PDF-1.7 the contract");
const routes = [
  { path: "/sign", element: <Sign /> },
  { path: "/sign/:documentId", element: <Sign /> },
];

let receipts = 0;
const receipt = (over: Partial<AssentReceipt>): AssentReceipt =>
  ({ id: `rec-${receipts++}`, object: "assent.receipt", document_id: "doc-1", parent_hash: null, ...over }) as AssentReceipt;
const stamped = () => api.stampEvent.mock.calls.map((c) => c[0]);

async function sentLink(chainEvents: (hash: string) => AssentReceipt[]) {
  const { key, exported } = await generateKey();
  api.downloadDocument.mockResolvedValue(await encrypt(PDF, key));
  const hash = await sha256(PDF);
  api.fetchDocumentChain.mockResolvedValue({ events: chainEvents(hash), event_count: chainEvents(hash).length });
  return { url: `/sign/doc-1#key=${exported}&wt=wt-1`, hash };
}

beforeEach(() => {
  URL.createObjectURL = vi.fn(() => "blob:signed"); // jsdom has no object URLs
  api.stampEvent.mockImplementation(async (e) => receipt(e));
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("Sign, self-sign", () => {
  it("sends a visit without a handed-off PDF back home", async () => {
    renderAt("/sign?p=gone", routes);
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/"));
    expect(api.stampEvent).not.toHaveBeenCalled();
  });

  it("registers the PDF as a new document, then each placed field on top of it", async () => {
    const token = stagePending({ filename: "mine.pdf", bytes: PDF });
    renderAt(`/sign?p=${token}`, routes);
    await screen.findByText("mine.pdf");
    const hash = await sha256(PDF);
    await waitFor(() => expect(stamped()).toHaveLength(1));
    expect(stamped()[0]).toMatchObject({ event_type: "created", event_index: 0, parent_hash: null, document_hash: hash });
    expect(api.fetchDocumentChain).not.toHaveBeenCalled(); // nothing was sent, so there is no chain to join

    fireEvent.click(screen.getByText("page 1"));
    await waitFor(() => expect(stamped()).toHaveLength(2));
    expect(stamped()[1]).toMatchObject({ event_type: "field_added", event_index: 1, parent_hash: hash });
    expect(stamped()[1].location).toMatchObject({ page: 1 });

    // An unsigned signature box blocks finishing until it is signed.
    expect((screen.getByRole("button", { name: "Review & Finish" }) as HTMLButtonElement).disabled).toBe(true);
    screen.getByText("Sign 1 remaining signature field to continue.");
  });
});

describe("Sign, signing while a field is still being written", () => {
  /** Self-sign, `created` written, one signature box placed whose `field_added` the server hasn't answered yet. */
  async function placedFieldAwaitingServer() {
    let answer!: { resolve: (r: AssentReceipt) => void; reject: (e: Error) => void };
    api.stampEvent.mockImplementation((e) =>
      e.event_type === "field_added"
        ? new Promise<AssentReceipt>((resolve, reject) => (answer = { resolve: () => resolve(receipt(e)), reject }))
        : Promise.resolve(receipt(e)),
    );
    renderAt(`/sign?p=${stagePending({ filename: "mine.pdf", bytes: PDF })}`, routes);
    await screen.findByText("mine.pdf");
    await waitFor(() => expect(stamped()).toHaveLength(1));
    fireEvent.click(screen.getByText("page 1"));
    await waitFor(() => expect(stamped()).toHaveLength(2));
    fireEvent.click(await screen.findByRole("button", { name: "Passkey" }));
    // However long the server takes, `signed` waits for the answer about the field before it goes out.
    await new Promise((r) => setTimeout(r, 50));
    expect(stamped().map((e) => e.event_type)).toEqual(["created", "field_added"]);
    return answer;
  }

  it("writes `signed` after the field it sits on, with the next index", async () => {
    const answer = await placedFieldAwaitingServer();
    answer.resolve(receipt({}));
    await waitFor(() => expect(stamped()).toHaveLength(3));
    expect(stamped().map((e) => [e.event_type, e.event_index])).toEqual([
      ["created", 0],
      ["field_added", 1],
      ["signed", 2],
    ]);
    await screen.findByText("Signed");
  });

  it("reuses the index of a refused write for the next one", async () => {
    const answer = await placedFieldAwaitingServer();
    answer.reject(new Error("409 Conflict"));
    await waitFor(() => expect(stamped()).toHaveLength(3));
    expect(stamped().map((e) => [e.event_type, e.event_index])).toEqual([
      ["created", 0],
      ["field_added", 1],
      ["signed", 1],
    ]);
    await screen.findByText("Signed");
  });
});

describe("Sign, from a sent link", () => {
  it("decrypts the sent PDF and chains `created` onto the sender's `uploaded` event", async () => {
    const { url, hash } = await sentLink((h) => [receipt({ event_type: "uploaded", event_index: 0, document_hash: h })]);
    renderAt(url, routes);
    await waitFor(() => expect(stamped()).toHaveLength(1));
    expect(api.downloadDocument).toHaveBeenCalledWith("doc-1");
    expect(stamped()[0]).toMatchObject({ document_id: "doc-1", event_type: "created", event_index: 1, parent_hash: hash });
    expect(screen.queryByText("Tamper check failed")).toBeNull();
  });

  it("warns when the decrypted PDF is not the one the sender registered", async () => {
    const { url } = await sentLink(() => [receipt({ event_type: "uploaded", event_index: 0, document_hash: "0".repeat(64) })]);
    renderAt(url, routes);
    await screen.findByText("Tamper check failed");
    screen.getByText(/doesn't match the hash the sender registered/);
  });

  it("shows a finished document, with nothing left to sign, when an old link is opened again", async () => {
    const { url } = await sentLink((h) => [
      receipt({ event_type: "uploaded", event_index: 0, document_hash: "0".repeat(64) }),
      receipt({ event_type: "created", event_index: 1, document_hash: "0".repeat(64) }),
      receipt({ id: "rec-final", event_type: "finalized", event_index: 2, document_hash: h }),
    ]);
    renderAt(url, routes);
    await screen.findByText(/This document is already signed\. You are looking at the signed copy\./);
    screen.getByText("rec-final");
    expect(screen.queryByRole("button", { name: "Review & Finish" })).toBeNull();
    expect(api.stampEvent).not.toHaveBeenCalled();
  });

  it("explains a link whose ciphertext is gone", async () => {
    const { url } = await sentLink(() => []);
    api.downloadDocument.mockRejectedValue(new Error("404 Not Found"));
    renderAt(url, routes);
    await screen.findByText(/Couldn't open the shared document: 404 Not Found/);
  });
});
