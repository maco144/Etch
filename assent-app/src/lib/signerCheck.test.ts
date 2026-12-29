import { describe, expect, it } from "vitest";
import type { AssentChainResponse, AssentInclusionProof } from "./etch";
import { sha256OfString } from "./hash";
import { checkSigner, checkSigners, emailOnChainText } from "./signerCheck";
// Captured from the Python server, so this also pins the two implementations to each other.
import fixture from "./__fixtures__/signed-chain.json";

const chain = fixture.chain as unknown as AssentChainResponse;
const proof = fixture.proof as unknown as AssentInclusionProof;
const signed = chain.events[1];

/** Rebuild the hashes after changing the payload, as someone who controls the whole server could. */
async function rehash(payload: Record<string, unknown>, timestamp: number | string = proof.timestamp) {
  const payload_json = JSON.stringify(payload);
  const payload_hash = await sha256OfString(payload_json);
  const leaf_hash = await sha256OfString(`${proof.prev_root}:record_commit:${payload_hash}:${timestamp}`);
  const mmr_root = await sha256OfString(`${proof.prev_root}:${leaf_hash}`);
  return { proof: { ...proof, payload_json, payload_hash, leaf_hash, mmr_root }, receipt: { ...signed, leaf_hash } };
}

describe("checkSigner", () => {
  it("accepts a real server proof", async () => {
    expect(await checkSigner(signed, proof)).toBe("on-chain");
  });

  it("catches a changed signer, event type or position", async () => {
    expect(await checkSigner({ ...signed, signer: { ...signed.signer!, name: "Mallory" } }, proof)).toBe("mismatch");
    expect(await checkSigner({ ...signed, event_type: "field_added" }, proof)).toBe("mismatch");
    expect(await checkSigner({ ...signed, event_index: 2 }, proof)).toBe("mismatch");
  });

  it("catches a changed or withheld event, and a payload with the commitment stripped", async () => {
    const event_json = proof.event_json!.replace("zoe@", "eve@");
    expect(await checkSigner(signed, { ...proof, event_json })).toBe("mismatch");
    expect(await checkSigner(signed, { ...proof, event_json: null })).toBe("mismatch");
    const { event_sha256: _, ...stripped } = JSON.parse(proof.payload_json!);
    expect(await checkSigner(signed, { ...proof, payload_json: JSON.stringify(stripped) })).toBe("mismatch");
  });

  it("says a record from before the commitment is not covered", async () => {
    const { event_sha256: _, ...old } = JSON.parse(proof.payload_json!);
    const before = await rehash(old);
    expect(await checkSigner(before.receipt, { ...before.proof, event_json: null })).toBe("not-covered");
  });

  it("hashes a whole-second timestamp the way Python writes it", async () => {
    const whole = await rehash(JSON.parse(proof.payload_json!), "1797942216.0");
    expect(await checkSigner(whole.receipt, { ...whole.proof, timestamp: 1797942216 })).toBe("on-chain");
  });
});

describe("checkSigners", () => {
  it("reports the weakest signature, and null when nobody signed", async () => {
    expect(await checkSigners(chain, async () => proof)).toBe("on-chain");
    const two = { ...chain, events: [...chain.events, { ...signed, signer: { method: "drawn" as const } }] };
    expect(await checkSigners(two, async () => proof)).toBe("mismatch");
    expect(await checkSigners({ ...chain, events: [chain.events[0]] }, async () => proof)).toBeNull();
  });
});

describe("emailOnChainText", () => {
  it("follows the event, not a date", () => {
    expect(emailOnChainText({ name: "A", email_hash: "ab".repeat(32) } as never)).toMatch(/salted hash/);
    expect(emailOnChainText({ name: "A", email: "a@example.com" } as never)).toMatch(/older signature.*as typed/i);
    expect(emailOnChainText({ name: "A" } as never)).toBe("");
    expect(emailOnChainText(null)).toBe("");
  });
});
