import type { AssentReceipt } from "./etch";

/** What a signing link holds once its document is finished. */
export interface FinishedDocument {
  /** The event that finished it. Nothing after it counts. */
  finalized: AssentReceipt;
  /**
   * "signed": the PDF is the finished one. "original": it is still the one that was sent, because the signer's
   * browser never returned the signed copy. "unknown": it is neither, so it was swapped.
   */
  copy: "signed" | "original" | "unknown";
  signer: { name: string; email: string };
}

/** Null while the document can still be signed. `hash` is the SHA-256 of the PDF the link opened. */
export function finishedDocument(events: AssentReceipt[], hash: string): FinishedDocument | null {
  const end = events.findIndex((e) => e.event_type === "finalized");
  if (end < 0) return null;
  const finalized = events[end];
  const before = events.slice(0, end);
  const signer = before.filter((e) => e.event_type === "signed").pop()?.signer;
  const sent = before.find((e) => e.event_type === "uploaded") ?? before[0];
  return {
    finalized,
    copy: finalized.document_hash === hash ? "signed" : sent?.document_hash === hash ? "original" : "unknown",
    signer: { name: signer?.name ?? "", email: signer?.email ?? "" },
  };
}
