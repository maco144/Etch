// Signature strategies for Assent. Two modes:
//   draw:     capture a trace on a canvas → PNG data URL
//   webauthn: sign a statement naming the PDF and signer with a passkey (Touch ID etc.)
//
// Drawn signatures are good enough for ESIGN/UETA. A passkey adds a signature
// anyone can check: the holder of that key approved this document under this
// name. It doesn't prove who the holder is.

import type { PasskeyProof } from "./etch";
import { bufferToBase64, hexToBytes, sha256OfString, toArrayBuffer } from "./hash";

export type SignatureMode = "drawn" | "webauthn";

export interface DrawnSignature {
  mode: "drawn";
  pngDataUrl: string;
  widthPx: number;
  heightPx: number;
}

/** A passkey made in this session. Browsers reveal the public key only at creation, so keep it for reuse. */
export interface Passkey {
  credentialId: string;
  publicKey: string;
}

export interface WebAuthnSignature {
  mode: "webauthn";
  passkey: Passkey;
  proof: PasskeyProof;
  pngDataUrl: string; // Visual "Signed by passkey" stamp for the flatten step.
  widthPx: number;
  heightPx: number;
}

export type CapturedSignature = DrawnSignature | WebAuthnSignature;

// ---------------------------------------------------------------------------
// WebAuthn
// ---------------------------------------------------------------------------

const RP_NAME = "Etch Assent";

/** Make a new passkey on this device. `identity` is what the device's own passkey list will show. */
export async function createPasskey(
  identity: { email?: string; name?: string },
  verification: UserVerificationRequirement = "preferred",
): Promise<Passkey> {
  requireWebAuthn();
  const created = (await navigator.credentials.create({
    publicKey: {
      challenge: crypto.getRandomValues(new Uint8Array(32)), // unused: without attestation nothing signs it
      rp: { id: window.location.hostname, name: RP_NAME },
      user: {
        id: crypto.getRandomValues(new Uint8Array(16)),
        name: identity.email ?? "signer",
        displayName: identity.name ?? "Signer",
      },
      pubKeyCredParams: [
        { type: "public-key", alg: -7 }, // ES256
        { type: "public-key", alg: -257 }, // RS256
      ],
      authenticatorSelection: { userVerification: verification, residentKey: "preferred" },
      timeout: 60_000,
      attestation: "none",
    },
  })) as PublicKeyCredential | null;
  if (!created) throw new Error("Passkey enrollment cancelled");
  const publicKey = (created.response as AuthenticatorAttestationResponse).getPublicKey?.();
  if (!publicKey) throw new Error("This browser can't share the passkey's public key. Try another browser.");
  return { credentialId: bufferToBase64(created.rawId), publicKey: bufferToBase64(publicKey) };
}

/** Have a passkey sign SHA-256(statement) as the WebAuthn challenge. */
export async function signStatement(
  statement: string,
  passkey: Passkey,
  verification: UserVerificationRequirement = "preferred",
): Promise<PasskeyProof> {
  requireWebAuthn();
  const assertion = (await navigator.credentials.get({
    publicKey: {
      // WebAuthn's challenge is typed as ArrayBufferView<ArrayBuffer> in TS 5.7+,
      // so we hand it a fresh ArrayBuffer rather than a plain Uint8Array view.
      challenge: toArrayBuffer(hexToBytes(await sha256OfString(statement))),
      rpId: window.location.hostname,
      allowCredentials: [{ id: toArrayBuffer(base64ToBytes(passkey.credentialId)), type: "public-key" }],
      userVerification: verification,
      timeout: 60_000,
    },
  })) as PublicKeyCredential | null;
  if (!assertion) throw new Error("Passkey signature cancelled");
  const response = assertion.response as AuthenticatorAssertionResponse;
  return {
    statement,
    public_key: passkey.publicKey,
    client_data_json: bufferToBase64(response.clientDataJSON),
    authenticator_data: bufferToBase64(response.authenticatorData),
    signature: bufferToBase64(response.signature),
  };
}

function requireWebAuthn() {
  if (!window.PublicKeyCredential) throw new Error("Passkeys are not supported in this browser.");
}

/**
 * Create or re-use a passkey, then have it sign SHA-256(statement) as the
 * WebAuthn challenge. Returns everything a verifier needs, for the Etch record.
 */
export async function signWithPasskey(args: {
  statement: string;
  userEmail?: string;
  userName?: string;
  existing?: Passkey;
  /** "required" makes the device check a fingerprint, face or PIN, not just a touch. */
  verification?: UserVerificationRequirement;
}): Promise<WebAuthnSignature> {
  const passkey = args.existing ?? (await createPasskey({ email: args.userEmail, name: args.userName }, args.verification));
  return {
    mode: "webauthn",
    passkey,
    proof: await signStatement(args.statement, passkey, args.verification),
    pngDataUrl: renderPasskeyStamp(args.userEmail ?? "passkey"),
    widthPx: 320,
    heightPx: 96,
  };
}

function base64ToBytes(b64: string): Uint8Array {
  const binary = atob(b64.replace(/-/g, "+").replace(/_/g, "/"));
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) out[i] = binary.charCodeAt(i);
  return out;
}

/**
 * Render a simple "Signed with passkey — {identity}" stamp as a PNG data URL.
 * Used as the visual signature when the user picks WebAuthn.
 */
function renderPasskeyStamp(identity: string): string {
  const w = 320;
  const h = 96;
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d")!;

  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, w, h);

  ctx.strokeStyle = "#7c6aff";
  ctx.lineWidth = 2;
  ctx.strokeRect(1, 1, w - 2, h - 2);

  ctx.fillStyle = "#1a1a26";
  ctx.font = "600 16px -apple-system, Segoe UI, sans-serif";
  ctx.fillText("✓ Signed with passkey", 18, 30);

  ctx.fillStyle = "#55556a";
  ctx.font = "12px -apple-system, Segoe UI, sans-serif";
  ctx.fillText(identity, 18, 52);

  const ts = new Date().toISOString().replace("T", " ").slice(0, 16) + " UTC";
  ctx.fillText(ts, 18, 70);

  ctx.fillStyle = "#7c6aff";
  ctx.font = "10px SF Mono, Cascadia Code, monospace";
  ctx.fillText("etch.locker/assent", 18, 86);

  return canvas.toDataURL("image/png");
}
