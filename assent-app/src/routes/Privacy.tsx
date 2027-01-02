import { Link } from "react-router-dom";
import { pathFor } from "../lib/routing";

/** What Etch Assent keeps about a signer, and for how long. Keep in step with etch/assent_api.py. */
export default function Privacy() {
  return (
    <div className="max-w-2xl mx-auto px-6 py-12 space-y-8 text-sm text-text-dim leading-relaxed">
      <div>
        <h1 className="text-2xl font-semibold text-text mb-2">Privacy notice</h1>
        <p>What Etch Assent keeps when you sign, and for how long.</p>
      </div>

      <section className="space-y-2">
        <h2 className="text-base font-medium text-text">Kept forever, on the public chain</h2>
        <p>
          Every step of a signing is added to a public, append-only chain so anyone can check it later. Nothing
          on it can be changed or removed, by us or anyone else. For each step it holds:
        </p>
        <ul className="list-disc pl-5 space-y-1">
          <li>the SHA-256 fingerprint of the PDF (not the PDF), the kind of step and when it happened;</li>
          <li>where a field or signature sits on the page;</li>
          <li>
            for a signature: the <strong className="text-text">name you type</strong>, how you signed (drawn or
            passkey), and for a passkey its public key and signature;
          </li>
          <li>
            a <strong className="text-text">salted hash of your email</strong>, not the email itself. Only Etch
            holds the salt, so the chain alone doesn&apos;t reveal your email. Someone who already suspects your
            address could still ask Etch to hash it and compare; Etch limits how often anyone can ask.
          </li>
        </ul>
        <p>Leave the name and email blank to sign anonymously.</p>
      </section>

      <section className="space-y-2">
        <h2 className="text-base font-medium text-text">Older signatures</h2>
        <p>
          Signatures made before Etch began hashing emails keep the signer&apos;s email on the chain as typed,
          not a hash. Those entries stay as they are: the chain can&apos;t be changed, so they can&apos;t be
          removed.
        </p>
      </section>

      <section className="space-y-2">
        <h2 className="text-base font-medium text-text">Documents: 30 days</h2>
        <p>
          When you sign on this device, your PDF never leaves it. When a document is sent to you to sign, it is
          encrypted in the sender&apos;s browser and Etch stores only the encrypted copy, which it cannot read.
          The encrypted copy is kept for 30 days, then deleted. Encrypted backups of Etch&apos;s servers keep a
          copy for a limited time after that, still unreadable without the key in your link.
        </p>
      </section>

      <section className="space-y-2">
        <h2 className="text-base font-medium text-text">Also kept</h2>
        <ul className="list-disc pl-5 space-y-1">
          <li>
            Your browser&apos;s user agent and platform are stored with each step. They are never published.
          </li>
          <li>
            Your IP address is used to limit abuse and is never stored with your signature or on the chain.
          </li>
        </ul>
      </section>

      <section className="space-y-2">
        <h2 className="text-base font-medium text-text">Who is responsible</h2>
        <p>
          Rising Sun runs Etch Assent and is responsible for the data described here. To ask about it, write to:
        </p>
        <address className="not-italic">
          Rising Sun
          <br />
          95 W Court St
          <br />
          Doylestown, PA 18901
        </address>
      </section>

      <p>
        <Link to={pathFor("home")}>Back to signing</Link>
      </p>
    </div>
  );
}
