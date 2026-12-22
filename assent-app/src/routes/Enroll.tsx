import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { decrypt, encrypt, importKey, readKeyFromFragment, readWriteTokenFromFragment } from "../lib/crypto";
import { approverCode, enrollmentStatement, parseEnrollment, type Invite, type Registration } from "../lib/enroll";
import { downloadDocument, replaceDocument } from "../lib/etch";
import { toArrayBuffer } from "../lib/hash";
import { createPasskey, signStatement } from "../lib/signatures";

type State =
  | { kind: "loading" }
  | { kind: "invited"; invite: Invite; busy: boolean; error?: string }
  | { kind: "registered"; code: string; justNow: boolean }
  | { kind: "broken"; message: string };

/** An approver opens their invite here and registers one passkey to approve with from then on. */
export default function Enroll() {
  const enrollmentId = useParams<{ enrollmentId: string }>().enrollmentId!;
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    let cancelled = false;
    open(enrollmentId)
      .then((next) => !cancelled && setState(next))
      .catch((err) => !cancelled && setState({ kind: "broken", message: message(err) }));
    return () => {
      cancelled = true;
    };
  }, [enrollmentId]);

  const register = async (invite: Invite) => {
    setState({ kind: "invited", invite, busy: true });
    try {
      const passkey = await createPasskey(invite, "required");
      const proof = await signStatement(enrollmentStatement(enrollmentId, invite), passkey, "required");
      const reply: Registration = {
        type: "etch-assent-approver/1",
        credential_id: passkey.credentialId,
        passkey: proof,
      };
      const key = await importKey(readKeyFromFragment()!);
      const blob = await encrypt(new TextEncoder().encode(JSON.stringify(reply)), key);
      await replaceDocument(enrollmentId, toArrayBuffer(blob), readWriteTokenFromFragment()!);
      setState({ kind: "registered", code: await approverCode(enrollmentId, passkey.publicKey), justNow: true });
    } catch (err) {
      setState({ kind: "invited", invite, busy: false, error: message(err) });
    }
  };

  return (
    <div className="max-w-xl mx-auto px-6 py-16">
      {state.kind === "loading" && <p className="text-text-dim">Opening your invite…</p>}

      {state.kind === "broken" && (
        <div role="alert">
          <h1 className="text-2xl font-semibold mb-3">This invite can&apos;t be opened</h1>
          <p className="text-text-dim">{state.message} Ask for a new invite.</p>
        </div>
      )}

      {state.kind === "invited" && (
        <>
          <h1 className="text-3xl font-semibold leading-tight mb-4">
            {state.invite.organization} wants you to approve with a passkey
          </h1>
          <p className="text-text-dim mb-6">
            You register once, on a device only you use. After that, approvals sent to you need this passkey, and you
            unlock it with your fingerprint, face or PIN.
          </p>
          <div className="card p-5 mb-6">
            <div className="font-medium">{state.invite.name}</div>
            <div className="text-sm text-text-dim">{state.invite.email}</div>
          </div>
          <button
            type="button"
            className="btn-primary disabled:opacity-40"
            disabled={state.busy}
            onClick={() => void register(state.invite)}
          >
            {state.busy ? "Waiting for your device…" : "Register my passkey"}
          </button>
          <p className="text-sm text-text-dim mt-4">Not you? Close this page and tell the person who sent it.</p>
          {state.error && (
            <p role="alert" className="text-sm text-danger mt-4">
              {state.error}
            </p>
          )}
        </>
      )}

      {state.kind === "registered" && (
        <>
          <h1 className="text-3xl font-semibold leading-tight mb-4">
            {state.justNow ? "One step left: read out this code" : "This invite has been used"}
          </h1>
          <p className="font-mono text-3xl sm:text-4xl tracking-wide my-8 whitespace-nowrap">{state.code}</p>
          <p className="text-text-dim">
            {state.justNow
              ? "Tell it to the person who invited you, face to face or on a call. You can't approve anything until they enter it."
              : "If you registered your passkey, this is the code to read out. If you didn't, tell the person who invited you that someone else used your link."}
          </p>
        </>
      )}
    </div>
  );
}

async function open(enrollmentId: string): Promise<State> {
  const exported = readKeyFromFragment();
  if (!exported || !readWriteTokenFromFragment()) throw new Error("Part of the link is missing.");
  const [blob, key] = await Promise.all([downloadDocument(enrollmentId), importKey(exported)]);
  const content = parseEnrollment(await decrypt(blob, key));
  if (content.type === "etch-assent-approver-invite/1") return { kind: "invited", invite: content, busy: false };
  return { kind: "registered", code: await approverCode(enrollmentId, content.passkey.public_key), justNow: false };
}

function message(err: unknown): string {
  if (err instanceof DOMException && err.name === "NotAllowedError") {
    return "Your device didn't finish making the passkey. Try again when you're ready.";
  }
  const text = err instanceof Error && err.message ? err.message : "The link may be incomplete";
  return /[.!?]$/.test(text) ? text : `${text}.`;
}
