import { describe, expect, it } from "vitest";
import type { AssentReceipt, SignerInfo } from "./etch";
import { finishedDocument } from "./finished";

const event = (event_type: string, document_hash: string, signer?: Partial<SignerInfo>) =>
  ({ id: `rec_${event_type}`, event_type, document_hash, signer }) as AssentReceipt;

const open = [event("uploaded", "sent"), event("created", "sent"), event("signed", "sent", { name: "Ann" })];
const done = [...open, event("finalized", "final")];

describe("finishedDocument", () => {
  it("leaves a document alone that can still be signed", () => {
    expect(finishedDocument([], "sent")).toBeNull();
    expect(finishedDocument(open, "sent")).toBeNull();
  });

  it("knows the signed copy, and who signed it", () => {
    expect(finishedDocument(done, "final")).toMatchObject({
      copy: "signed",
      finalized: { id: "rec_finalized" },
      signer: { name: "Ann", email: "" },
    });
  });

  it("tells the original from the signed copy", () => {
    expect(finishedDocument(done, "sent")?.copy).toBe("original");
  });

  it("does not know a swapped PDF", () => {
    expect(finishedDocument(done, "other")?.copy).toBe("unknown");
  });

  it("lets nothing after the first finalized count", () => {
    const later = [...done, event("created", "final"), event("signed", "x", { name: "Eve" }), event("finalized", "x")];
    expect(finishedDocument(later, "final")).toMatchObject({ copy: "signed", signer: { name: "Ann" } });
    expect(finishedDocument(later, "x")?.copy).toBe("unknown");
  });
});
