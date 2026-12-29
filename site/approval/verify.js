// Checks a PLC evidence file in the browser. A port of examples/plc_approval/verify.py, and the two must
// report the same problems: tests/test_approval_replay.py compares them.
//
// Numbers in the chain formula are written the way Python prints them, which JavaScript matches for every
// timestamp that isn't a whole second.

const GENESIS = "0".repeat(64);
const CLOCK_TOLERANCE_S = 120;
const utf8 = new TextEncoder();
const parse = JSON.parse;

const bytes = (b64) => Uint8Array.from(atob(b64.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
const digest = async (data) =>
  new Uint8Array(await crypto.subtle.digest("SHA-256", typeof data === "string" ? utf8.encode(data) : data));
const sha256 = async (data) => [...(await digest(data))].map((b) => b.toString(16).padStart(2, "0")).join("");
const same = (...values) => values.every((v) => v === values[0]);

async function proofProblems(proof, recordHash) {
  const problems = [];
  if ((await sha256(proof.payload_json)) !== proof.payload_hash) problems.push("the chain entry's payload was altered");
  if (parse(proof.payload_json).record_hash !== recordHash)
    problems.push("the content does not match the hash on the chain");
  const leaf = await sha256(`${proof.prev_root}:record_commit:${proof.payload_hash}:${proof.timestamp}`);
  if (leaf !== proof.leaf_hash) problems.push("the chain entry does not recompute");
  if ((await sha256(`${proof.prev_root}:${proof.leaf_hash}`)) !== proof.mmr_root)
    problems.push("the chain root does not recompute");
  return problems;
}

/** Can this browser check the gateway's own signatures? Older ones lack Ed25519. */
async function hasEd25519() {
  try {
    await crypto.subtle.importKey("raw", bytes("11qYAYKxCrfVS_7TyWQHOg7hcvPapiMlrwIaaPcHURo"), "Ed25519", false, ["verify"]);
    return true;
  } catch {
    return false;
  }
}

async function signatureOk(publicKey, message, signature) {
  try {
    const key = await crypto.subtle.importKey("raw", bytes(publicKey), "Ed25519", false, ["verify"]);
    return await crypto.subtle.verify("Ed25519", key, bytes(signature), utf8.encode(message));
  } catch {
    return false;
  }
}

/** WebAuthn gives ECDSA signatures as DER; WebCrypto wants r and s as 32 bytes each. */
function derToRaw(der) {
  const out = new Uint8Array(64);
  let at = 2;
  for (const end of [32, 64]) {
    let part = der.slice(at + 2, at + 2 + der[at + 1]);
    at += 2 + der[at + 1];
    while (part.length > 32 && part[0] === 0) part = part.slice(1);
    out.set(part, end - part.length);
  }
  return out;
}

/** Did the registered approver's own device sign this document, after a fingerprint, face or PIN check? */
async function passkeyOk(passkey, approver, emailHash, documentId, documentSha256) {
  try {
    const [clientData, authenticator] = [bytes(passkey.client_data_json), bytes(passkey.authenticator_data)];
    const client = parse(new TextDecoder().decode(clientData));
    const said = parse(passkey.statement);
    // Since /2 the statement names Etch's salted hash of the email, which only Etch can recompute, so it must be
    // the hash on the Assent event (kept in the gateway's signed approved record); the registered key says who signed.
    // Mirrors _statements in examples/plc_approval/verify.py.
    const common = { document_id: documentId, document_hash: documentSha256, name: approver.name };
    const expected = said && said.type === "etch-assent-passkey/2" && typeof emailHash === "string" && emailHash
      ? { type: "etch-assent-passkey/2", ...common, email_hash: emailHash }
      : { type: "etch-assent-passkey/1", ...common, email: approver.email };
    const challenge = btoa(String.fromCharCode(...(await digest(passkey.statement))))
      .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    if (Object.keys(said).length !== Object.keys(expected).length || Object.keys(expected).some((k) => said[k] !== expected[k])
        || client.type !== "webauthn.get" || client.challenge !== challenge || (authenticator[32] & 0x05) !== 0x05) return false;
    const signed = new Uint8Array([...authenticator, ...(await digest(clientData))]);
    const [spki, signature] = [bytes(approver.public_key), bytes(passkey.signature)];
    const ec = await crypto.subtle.importKey("spki", spki, { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]).catch(() => null);
    if (ec) return await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, ec, derToRaw(signature), signed);
    const rsa = await crypto.subtle.importKey("spki", spki, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"]);
    return await crypto.subtle.verify("RSASSA-PKCS1-v1_5", rsa, signature, signed);
  } catch {
    return false;
  }
}

/** Does this diff, as the approver saw it, turn one text into the other? Every changed line has to be in it. */
function diffFits(diff, before, after) {
  if (before === after) return diff === "";
  const [from, to, body] = [before.split("\n"), after.split("\n"), diff.split("\n")];
  if (body[0] !== "--- before" || body[1] !== "+++ after") return false;
  let [i, j] = [0, 0];
  for (const line of body.slice(2)) {
    const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@$/);
    if (hunk) { while (i < hunk[1] - 1) if (from[i++] !== to[j++]) return false; }
    else if (line[0] === "-") { if (from[i++] !== line.slice(1)) return false; }
    else if (line[0] === "+") { if (to[j++] !== line.slice(1)) return false; }
    else if (line[0] !== " " || from[i++] !== line.slice(1) || to[j++] !== line.slice(1)) return false;
  }
  return from.slice(i).join("\n") === to.slice(j).join("\n") && from.length - i === to.length - j;
}

/** For code: are the full programs in the file, and is the recorded diff really the difference? */
async function programProblems(record, programs) {
  const wanted = ["sha256", "before_sha256", "after_sha256"].filter((k) => k in record).map((k) => record[k]);
  if (wanted.some((d) => !Object.hasOwn(programs, d))) return ["the program text is missing from the file"];
  const texts = wanted.map((d) => programs[d]);
  for (const [i, text] of texts.entries()) if ((await sha256(text)) !== wanted[i]) return ["the program text was altered"];
  if ("diff" in record && !diffFits(record.diff, ...texts)) return ["the lines shown for approval are not the lines that changed"];
  return [];
}

/** The approver whose passkey was required when this change was sent out. */
function approverFor(changeId, history) {
  const sent = history.findIndex((r) => r.kind === "approval_requested" && r.change_id === changeId);
  return history.slice(0, Math.max(sent, 0)).findLast((r) => r.kind === "approver_registered");
}

/** Everything that must be true before a write counts as approved by a person. */
async function writeProblems(written, history, times, approvals) {
  const mine = {};
  for (const r of history) if (r.change_id === written.change_id && r.kind !== "refused") mine[r.kind] = r;
  const { proposal, approval_requested: requested, approved } = mine;
  if (!(proposal && requested && approved)) return ["it was written without a complete approval before it"];
  const files = approvals[written.change_id];
  if (!files) return ["the signed document is missing from the file"];
  const [sent, signed] = [bytes(files.sent_pdf), bytes(files.signed_pdf)];
  const problems = [];
  if (!same(proposal._hash, requested.proposal_sha256, approved.proposal_sha256))
    problems.push("the approval is for a different proposal");
  if (!new TextDecoder("latin1").decode(sent).includes(proposal._hash))
    problems.push("the document sent for signature does not name this proposal");
  if ((await sha256(sent)) !== requested.document_sha256) problems.push("the document sent for signature was altered");
  const signedHash = await sha256(signed);
  if (signedHash !== approved.signed_pdf_sha256) problems.push("the signed document was altered");
  if (!same(proposal.after, approved.will_write, written.after) || proposal.before !== written.before)
    problems.push("the value written is not the value that was approved");
  if (proposal.after_sha256 !== written.after_sha256)
    problems.push("the program released is not the program that was approved");
  const approver = approverFor(written.change_id, history);
  if (approver && !(await passkeyOk(files.approver_passkey, approver, approved.signer?.email_hash, requested.document_id,
      requested.document_sha256)))
    problems.push(`it was not signed with ${approver.name}'s registered passkey`);
  const proof = files.assent_proof;
  problems.push(...(await proofProblems(proof, signedHash)).map((p) => `Assent proof: ${p}`));
  if (parse(proof.payload_json).external_id !== requested.document_id)
    problems.push("the Assent proof is for a different document");
  if (!(times[proposal._hash] - CLOCK_TOLERANCE_S <= proof.timestamp && proof.timestamp <= times[approved._hash] + CLOCK_TOLERANCE_S))
    problems.push("the signature was not made between the proposal and the write");
  return problems;
}

/** Returns { ok, problems, count, approved, unapproved, gatewaySignaturesChecked, releases }.
 *  For code, releases lists every version that was live, oldest first, and who approved it. */
export async function verify(evidence, root) {
  const [problems, history, times] = [[], [], {}];
  const ed25519 = await hasEd25519();
  const code = evidence.format === "etch-code-evidence/1", releases = [];
  let [keys, prevRoot, rootSeen, live, approved, unapproved] = [{}, GENESIS, false, null, 0, 0];

  for (const [i, entry] of evidence.records.entries()) {
    const { proof } = entry;
    const hash = await sha256(entry.signed_json);
    const record = parse(entry.signed_json);
    const { kind } = record;
    const found = await proofProblems(proof, hash);
    if (proof.prev_root !== prevRoot || proof.leaf_index !== i) found.push("it does not follow the record before it");
    prevRoot = proof.mmr_root;
    rootSeen ||= prevRoot === root;

    if (i === 0) {
      keys = record.keys ?? {};
      if (kind !== "baseline") found.push("the file does not start at the baseline record");
    } else if (kind === "baseline") found.push("the log starts over here, which could hide a change");
    const key = keys[kind === "proposal" ? "agent" : "gateway"] ?? {};
    if (record.key_id !== key.id || (ed25519 && !(await signatureOk(key.public ?? "", entry.signed_json, entry.signature))))
      found.push("the signature on it is not valid");

    if (kind === "baseline") live = code ? record.commit : record.setpoint;
    else if (kind === "written" || kind === "unapproved_change") {
      if (record.before !== live) found.push(`a ${code ? "release" : "setpoint change"} is missing before it`);
      live = record.after;
      if (kind === "written") {
        const wrong = await writeProblems(record, history, times, evidence.approvals);
        found.push(...wrong);
        if (!wrong.length) approved += 1;
      } else unapproved += 1;
    }
    if (code && ["baseline", "proposal", "written", "unapproved_change"].includes(kind)) {
      found.push(...await programProblems(record, evidence.programs));
      if (kind !== "proposal") releases.push({ commit: live, sha256: record.after_sha256 ?? record.sha256, at: record.at,
        how: kind, approver: kind === "written" ? approverFor(record.change_id, history)?.name : undefined });
    }
    times[hash] = proof.timestamp;
    history.push({ ...record, _hash: hash });
    problems.push(...found.map((p) => `record ${i} (${kind}): ${p}`));
  }
  if (!history.length) problems.push("the file has no records");
  if (root && !rootSeen)
    problems.push("the chain never reaches the root you were given: history was rewritten or cut short");
  return { ok: !problems.length, problems, count: history.length, approved, unapproved, gatewaySignaturesChecked: ed25519, releases };
}

/** The newest release that is exactly this text, or undefined if it was never released. */
export async function findRelease(releases, text) {
  const digest = await sha256(text);
  return releases.findLast((r) => r.sha256 === digest);
}

/** Ways someone might doctor the file. Each returns a changed copy. */
export const TAMPER = {
  number(evidence) {
    return editLast(evidence, "written", (r) => ({ ...r, after: 378 }));
  },
  code(evidence) {
    const copy = structuredClone(evidence);
    for (const digest in copy.programs) copy.programs[digest] = copy.programs[digest].replace("T#1200ms", "T#5000ms");
    return copy;
  },
  signer(evidence) {
    const copy = structuredClone(evidence);
    for (const files of Object.values(copy.approvals)) {
      const said = files.approver_passkey;
      if (said) said.statement = said.statement.replace(/"name":"[^"]*"/, '"name":"Sam Cole"');
    }
    return copy;
  },
  remove(evidence) {
    const copy = structuredClone(evidence);
    copy.records.pop();
    return copy;
  },
};

function editLast(evidence, kind, change) {
  const copy = structuredClone(evidence);
  const entry = copy.records.findLast((r) => parse(r.signed_json).kind === kind);
  entry.signed_json = JSON.stringify(change(parse(entry.signed_json)));
  return copy;
}
