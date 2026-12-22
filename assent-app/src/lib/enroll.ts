// Registering an approver's passkey. The invite and the reply are both encrypted
// with the key in the link, so Etch can't read either. Python twin: etch/enroll.py.

import type { PasskeyProof } from "./etch";
import { sha256OfString } from "./hash";
import type { Passkey } from "./signatures";

export interface Invite {
  type: "etch-assent-approver-invite/1";
  organization: string;
  name: string;
  email: string;
}

export interface Registration {
  type: "etch-assent-approver/1";
  credential_id: string;
  passkey: PasskeyProof;
}

/** What a registered approver's sign link says about who must sign. */
export interface ApproverHint {
  name: string;
  email: string;
  passkey: Passkey;
}

const CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";

export function parseEnrollment(bytes: Uint8Array): Invite | Registration {
  const value = JSON.parse(new TextDecoder().decode(bytes));
  if (value.type !== "etch-assent-approver-invite/1" && value.type !== "etch-assent-approver/1") {
    throw new Error("this link isn't an approver invite");
  }
  return value;
}

export function enrollmentStatement(enrollmentId: string, invite: Invite): string {
  return JSON.stringify({
    type: "etch-assent-approver/1",
    enrollment_id: enrollmentId,
    organization: invite.organization,
    name: invite.name,
    email: invite.email,
  });
}

/** The code the approver reads out. It depends on their key, so another person's passkey gives another code. */
export async function approverCode(enrollmentId: string, publicKey: string): Promise<string> {
  const hex = await sha256OfString(`${enrollmentId}:${publicKey}`);
  const code = Array.from({ length: 12 }, (_, i) => CODE_ALPHABET[parseInt(hex.slice(i * 2, i * 2 + 2), 16) % 32]);
  return [0, 4, 8].map((i) => code.slice(i, i + 4).join("")).join("-");
}

/** Read `approver=` from a sign link's fragment. Null for ordinary links. */
export function parseApproverHint(fragment: string): ApproverHint | null {
  const raw = new URLSearchParams(fragment.replace(/^#/, "")).get("approver");
  if (!raw) return null;
  const binary = atob(raw.replace(/-/g, "+").replace(/_/g, "/"));
  const value = JSON.parse(new TextDecoder().decode(Uint8Array.from(binary, (c) => c.charCodeAt(0))));
  return {
    name: value.name,
    email: value.email,
    passkey: { credentialId: value.credential_id, publicKey: value.public_key },
  };
}
