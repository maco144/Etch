// Does the chain back up the signer shown on the Verify page? Recomputed here
// from the proof, so the answer doesn't rest on Etch saying so.

import type { AssentChainResponse, AssentInclusionProof, AssentReceipt } from "./etch";
import { sha256OfString } from "./hash";

export type SignerCheck =
  | "on-chain" // the leaf commits to this exact event, signer included
  | "not-covered" // recorded before events were committed: only the PDF is covered
  | "mismatch"; // the proof fails, or commits to something else

const EVENT_FIELDS = [
  "document_id", "event_type", "event_index", "document_hash", "parent_hash", "signer", "location",
] as const;

/** JSON with sorted keys and no nulls, so two spellings of one value compare equal. */
function stable(value: unknown): string {
  return JSON.stringify(value ?? null, (_key, v: unknown) =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(Object.entries(v).filter(([, x]) => x !== null).sort(([a], [b]) => (a < b ? -1 : 1)))
      : v,
  );
}

/** The leaf hashes Python's float text. It differs from JS only on whole seconds: "1.0" against "1". */
function pythonFloat(n: number): string {
  return Number.isInteger(n) ? `${n}.0` : String(n);
}

export async function checkSigner(receipt: AssentReceipt, proof: AssentInclusionProof): Promise<SignerCheck> {
  if (proof.payload_json === null) return "not-covered";
  if ((await sha256OfString(proof.payload_json)) !== proof.payload_hash) return "mismatch";
  const leaf = await sha256OfString(
    `${proof.prev_root}:record_commit:${proof.payload_hash}:${pythonFloat(proof.timestamp)}`,
  );
  if (leaf !== proof.leaf_hash || leaf !== receipt.leaf_hash) return "mismatch";
  if ((await sha256OfString(`${proof.prev_root}:${leaf}`)) !== proof.mmr_root) return "mismatch";

  const payload = JSON.parse(proof.payload_json) as { event_sha256?: string };
  if (payload.event_sha256 === undefined) return "not-covered";
  if (!proof.event_json || (await sha256OfString(proof.event_json)) !== payload.event_sha256) return "mismatch";
  const event = JSON.parse(proof.event_json) as Record<string, unknown>;
  return EVENT_FIELDS.every((k) => stable(event[k]) === stable(receipt[k])) ? "on-chain" : "mismatch";
}

/** The weakest result across every signature on the document, or null if there are none. */
export async function checkSigners(
  chain: AssentChainResponse,
  getProof: (recordId: string) => Promise<AssentInclusionProof>,
): Promise<SignerCheck | null> {
  const signed = chain.events.filter((e) => e.event_type === "signed" || e.event_type === "countersigned");
  if (signed.length === 0) return null;
  const results = await Promise.all(signed.map(async (e) => checkSigner(e, await getProof(e.id))));
  if (results.includes("mismatch")) return "mismatch";
  return results.includes("not-covered") ? "not-covered" : "on-chain";
}

/** What the chain holds of this signer's email. Read from the event itself, so it is right whatever day hashing went live. */
export function emailOnChainText(signer: AssentReceipt["signer"]): string {
  if (signer?.email_hash) return "The chain keeps the email only as a salted hash.";
  if (signer?.email) return "This is an older signature: the chain keeps its email as typed.";
  return "";
}
