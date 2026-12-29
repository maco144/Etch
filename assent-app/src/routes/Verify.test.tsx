// @vitest-environment jsdom
import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EtchApiError, type AssentChainResponse, type AssentReceipt } from "../lib/etch";
import { sha256 } from "../lib/hash";
import Verify from "./Verify";
import { pdfFile, renderAt } from "./testkit";

const api = vi.hoisted(() => ({
  resolveVerify: vi.fn(),
  verifyByHash: vi.fn(),
  fetchDocumentChain: vi.fn(),
  fetchProof: vi.fn(),
}));
vi.mock("../lib/etch", async (orig) => ({ ...(await orig<typeof import("../lib/etch")>()), ...api }));

const event = (event_type: AssentReceipt["event_type"], event_index: number, document_hash: string): AssentReceipt => ({
  id: `rec-${event_index}`,
  object: "assent.receipt",
  document_id: "doc-1",
  event_type,
  event_index,
  document_hash,
  parent_hash: null,
  leaf_hash: "l".repeat(64),
  mmr_root: "r".repeat(64),
  chain_position: event_index,
  namespace: "assent/public",
  server_timestamp: 1_767_000_000 + event_index,
  client_timestamp: null,
  verification_url: "",
});

const chain = (finalHash: string, intact = true): AssentChainResponse => ({
  object: "assent.chain",
  document_id: "doc-1",
  namespace: "assent/public",
  events: [event("created", 0, "a".repeat(64)), event("finalized", 1, finalHash)],
  event_count: 2,
  chain_intact: intact,
});

const routes = [
  { path: "/verify", element: <Verify /> },
  { path: "/verify/:recordOrDocId", element: <Verify /> },
];
const drop = (file: File) => fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [file] } });

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("Verify", () => {
  it("verifies a dropped PDF whose hash is the finalized one on the chain", async () => {
    const file = pdfFile("signed.pdf", "%PDF signed copy");
    const hash = await sha256(new Uint8Array(await file.arrayBuffer()));
    api.verifyByHash.mockResolvedValue({ document_ids: ["doc-1"] });
    api.fetchDocumentChain.mockResolvedValue(chain(hash));
    renderAt("/verify", routes);
    drop(file);
    await screen.findByText("Document verified");
    expect(api.verifyByHash).toHaveBeenCalledWith(hash);
    expect(api.fetchDocumentChain).toHaveBeenCalledWith("doc-1");
  });

  it("says not verified for a PDF that is on no chain, showing the hash it computed", async () => {
    const file = pdfFile("edited.pdf", "%PDF edited after signing");
    api.verifyByHash.mockResolvedValue({ document_ids: [] });
    renderAt("/verify", routes);
    drop(file);
    await screen.findByText("Not verified", { selector: "div.text-lg" });
    screen.getByText(`hashed: ${await sha256(new Uint8Array(await file.arrayBuffer()))}`);
    expect(api.fetchDocumentChain).not.toHaveBeenCalled();
  });

  it("loads the chain for a /verify/:id link and flags a broken chain", async () => {
    api.resolveVerify.mockResolvedValue(chain("f".repeat(64), false));
    renderAt("/verify/rec-1", routes);
    await screen.findByText("Chain tampering detected");
    expect(api.resolveVerify).toHaveBeenCalledWith("rec-1");
    expect(screen.queryByText("Document verified")).toBeNull();
  });

  it("explains an unknown id instead of showing a blank page", async () => {
    api.resolveVerify.mockRejectedValue(new EtchApiError("not found", 404));
    renderAt("/verify/nope", routes);
    await screen.findByText(/No Etch Assent chain found for this identifier/);
  });
});
