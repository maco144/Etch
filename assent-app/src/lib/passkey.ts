// What an Assent passkey signs, and how anyone checks it. The Python twin is
// etch/passkey.py; the two are pinned together by a shared fixture.

import type { AssentChainResponse, AssentReceipt, PasskeyProof } from "./etch";
import { bufferToBase64, bufferToHex, sha256OfString, toArrayBuffer } from "./hash";

const STATEMENT_TYPE = "etch-assent-passkey/2"; // names email_hash
const STATEMENT_TYPE_V1 = "etch-assent-passkey/1"; // named the plain email; only records from before the hash

export type PasskeyCheck =
  | "valid"
  | "unavailable" // signed before Assent kept what's needed to check it
  | "invalid";

/** The text the signer's device signs: this document, the name shown with the signature, and the salted
 *  hash Etch stores for the email (fetchEmailHash). Never the email itself: the statement is public forever. */
export function buildStatement(args: {
  documentId: string;
  documentHash: string;
  name?: string;
  emailHash?: string;
}): string {
  return JSON.stringify({
    type: STATEMENT_TYPE,
    document_id: args.documentId,
    document_hash: args.documentHash,
    name: args.name ?? null,
    email_hash: args.emailHash ?? null,
  });
}

export async function checkPasskey(receipt: AssentReceipt): Promise<PasskeyCheck> {
  const passkey = receipt.signer?.passkey;
  if (!passkey) return "unavailable";
  try {
    return (await verify(receipt, passkey)) ? "valid" : "invalid";
  } catch {
    return "invalid"; // malformed: bad base64, JSON or key
  }
}

/** The weakest result across every passkey signature, or null if there are none. */
export async function checkPasskeys(chain: AssentChainResponse): Promise<PasskeyCheck | null> {
  const signed = chain.events.filter((e) => e.signer?.method === "webauthn" || e.signer?.passkey);
  const results = await Promise.all(signed.map(checkPasskey));
  return (["invalid", "unavailable", "valid"] as const).find((r) => results.includes(r)) ?? null;
}

async function verify(receipt: AssentReceipt, passkey: PasskeyProof): Promise<boolean> {
  const said = JSON.parse(passkey.statement) as Record<string, unknown>;
  const common = {
    document_id: receipt.document_id,
    document_hash: receipt.document_hash,
    name: receipt.signer?.name ?? null,
  };
  const expected: Record<string, unknown> = said.type === STATEMENT_TYPE_V1
    ? { type: STATEMENT_TYPE_V1, ...common, email: receipt.signer?.email ?? null }
    : { type: STATEMENT_TYPE, ...common, email_hash: receipt.signer?.email_hash ?? null };
  const keys = Object.keys(expected);
  if (Object.keys(said).length !== keys.length || keys.some((k) => said[k] !== expected[k])) return false;

  const clientDataJson = fromBase64(passkey.client_data_json);
  const authenticatorData = fromBase64(passkey.authenticator_data);
  const clientData = JSON.parse(new TextDecoder().decode(clientDataJson)) as Record<string, string>;
  const challenge = base64url(await digest(new TextEncoder().encode(passkey.statement)));
  if (clientData.type !== "webauthn.get" || clientData.challenge !== challenge) return false;
  const siteHash = await sha256OfString(new URL(clientData.origin).hostname);
  if (bufferToHex(authenticatorData.slice(0, 32)) !== siteHash) return false;
  if (!(authenticatorData[32] & 0x01)) return false; // nobody was present

  const signed = new Uint8Array([...authenticatorData, ...(await digest(clientDataJson))]);
  const spki = toArrayBuffer(fromBase64(passkey.public_key));
  const signature = fromBase64(passkey.signature);
  const ecdsa = { name: "ECDSA", namedCurve: "P-256" };
  const ecKey = await crypto.subtle.importKey("spki", spki, ecdsa, false, ["verify"]).catch(() => null);
  if (ecKey) {
    return crypto.subtle.verify(
      { name: "ECDSA", hash: "SHA-256" }, ecKey, toArrayBuffer(derToRaw(signature)), toArrayBuffer(signed));
  }
  const rsa = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" };
  const rsaKey = await crypto.subtle.importKey("spki", spki, rsa, false, ["verify"]);
  if ((rsaKey.algorithm as RsaHashedKeyAlgorithm).modulusLength < 2048) return false;
  return crypto.subtle.verify(rsa, rsaKey, toArrayBuffer(signature), toArrayBuffer(signed));
}

/** WebAuthn gives ECDSA signatures as DER; WebCrypto wants r and s as 32 bytes each. */
function derToRaw(der: Uint8Array): Uint8Array {
  const out = new Uint8Array(64);
  let at = 2; // SEQUENCE header; a P-256 signature is always short enough for one length byte
  if (der[0] !== 0x30 || der[1] !== der.length - 2) throw new Error("bad DER");
  for (const end of [32, 64]) {
    if (der[at] !== 0x02) throw new Error("bad DER");
    let part = der.slice(at + 2, at + 2 + der[at + 1]);
    at += 2 + der[at + 1];
    while (part.length > 32 && part[0] === 0) part = part.slice(1);
    if (part.length > 32) throw new Error("bad DER");
    out.set(part, end - part.length);
  }
  if (at !== der.length) throw new Error("bad DER");
  return out;
}

async function digest(bytes: Uint8Array): Promise<Uint8Array> {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", toArrayBuffer(bytes)));
}

function fromBase64(text: string): Uint8Array {
  return Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
}

function base64url(bytes: Uint8Array): string {
  return bufferToBase64(bytes).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
