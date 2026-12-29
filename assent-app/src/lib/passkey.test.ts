import { describe, expect, it } from "vitest";
import type { AssentChainResponse, AssentReceipt, SignerInfo } from "./etch";
import { buildStatement, checkPasskey, checkPasskeys } from "./passkey";
// Signed by the software authenticator in tests/test_passkey.py: twelve ES256 keys, so the DER
// conversion meets short and padded integers, then one RS256.
import fixture from "./__fixtures__/passkey-events.json";

const events = fixture as unknown as AssentReceipt[];
const [event] = events;
const signer = event.signer!;
const withSigner = (change: Partial<SignerInfo>): AssentReceipt => ({ ...event, signer: { ...signer, ...change } });
const chainOf = (...list: AssentReceipt[]) => ({ events: list }) as unknown as AssentChainResponse;

describe("checkPasskey", () => {
  it("accepts every signature Python accepts", async () => {
    expect(await Promise.all(events.map(checkPasskey))).toEqual(events.map(() => "valid"));
  });

  it("builds the same statement Python signs, naming the email's hash and not the email", () => {
    const v2 = events.find((e) => e.signer?.email_hash)!;
    const statement = buildStatement({
      documentId: v2.document_id, documentHash: v2.document_hash, name: v2.signer!.name,
      emailHash: v2.signer!.email_hash,
    });
    expect(statement).toBe(v2.signer!.passkey!.statement);
    expect(statement).not.toContain("@");
  });

  it("catches a changed name, email, document or key", async () => {
    expect(await checkPasskey(withSigner({ name: "Mallory" }))).toBe("invalid");
    expect(await checkPasskey(withSigner({ email: undefined }))).toBe("invalid");
    const v2 = events.find((e) => e.signer?.email_hash)!;
    expect(await checkPasskey({ ...v2, signer: { ...v2.signer!, email_hash: "e2".repeat(32) } })).toBe("invalid");
    expect(await checkPasskey({ ...event, document_id: "doc_other" })).toBe("invalid");
    expect(await checkPasskey({ ...event, document_hash: "cd".repeat(32) })).toBe("invalid");
    const public_key = events[1].signer!.passkey!.public_key;
    expect(await checkPasskey(withSigner({ passkey: { ...signer.passkey!, public_key } }))).toBe("invalid");
  });

  it("treats junk as invalid instead of throwing", async () => {
    for (const field of Object.keys(signer.passkey!)) {
      for (const junk of ["", "!!", "AAAA", null]) {
        const passkey = { ...signer.passkey!, [field]: junk };
        expect(await checkPasskey(withSigner({ passkey }))).toBe("invalid");
      }
    }
  });
});

describe("checkPasskeys", () => {
  it("reports the weakest passkey and ignores drawn signatures", async () => {
    const drawn = withSigner({ method: "drawn", passkey: undefined });
    const old = withSigner({ passkey: undefined });
    expect(await checkPasskeys(chainOf(drawn))).toBeNull();
    expect(await checkPasskeys(chainOf(drawn, event))).toBe("valid");
    expect(await checkPasskeys(chainOf(event, old))).toBe("unavailable");
    expect(await checkPasskeys(chainOf(old, withSigner({ name: "Mallory" })))).toBe("invalid");
  });
});
