// What both replay pages share: stepping through a recorded run, and checking its evidence in the browser.
import { verify } from "./verify.js";

export const $ = (id) => document.getElementById(id);
export const root = document.querySelector("meta[name=chain-root]").content;

/** steps: [{ record, short, title, text, tone }]; draw(step, evidence); tamper: { button: [what we did, change] }. */
export async function replay({ steps, draw, tamper }) {
  $("command").textContent = `python verify.py evidence.json --root ${root}`;
  const evidence = await (await fetch("evidence.json")).json();
  const last = steps.length - 1;
  let step = 0, timer = null;

  function show(i) {
    step = i;
    const s = steps[i], tidy = (t) => t.replaceAll(" °F", "\u00a0°F");
    $("title").textContent = tidy(s.title); $("text").textContent = tidy(s.text); $("now").className = `now ${s.tone ?? ""}`;
    $("next").disabled = i === last;
    [...$("steps").children].forEach((li, n) => n === i ? li.firstChild.setAttribute("aria-current", "step") : li.firstChild.removeAttribute("aria-current"));
    draw(step, evidence);
  }
  function stop() { clearInterval(timer); timer = null; $("play").textContent = step === last ? "Play again" : "Play the run"; }
  $("play").onclick = () => {
    if (timer) return stop();
    show(0); $("play").textContent = "Pause";
    timer = setInterval(() => { show(step + 1); if (step === last) stop(); }, 4200);
  };
  $("next").onclick = () => { show(step + 1); stop(); };

  steps.forEach((s, i) => {
    const li = document.createElement("li"), b = document.createElement("button"), t = document.createElement("time"), d = document.createElement("span");
    const at = JSON.parse(evidence.records[s.record].signed_json).at;
    t.dateTime = at; t.textContent = at.slice(11, 19); t.title = "UTC"; d.textContent = s.short;
    b.append(t, d); b.onclick = () => { show(i); stop(); }; li.append(b); $("steps").append(li);
  });
  show(0); addEventListener("resize", () => draw(step, evidence));

  for (const b of document.querySelectorAll("[data-tamper]")) b.onclick = async () => {
    const [did, change] = tamper[b.dataset.tamper] ?? ["", (e) => e], r = await verify(change(evidence), root);
    const box = $("result"), head = document.createElement("b"), text = document.createElement("span");
    box.className = r.ok ? "ok" : "bad";
    head.textContent = r.ok ? `${r.count} records, unaltered and in order` : "Caught";
    text.textContent = r.ok ? `${r.approved} change, approved with the registered passkey. ${r.unapproved} unapproved.` : `${did} The check says: ${r.problems[0]}.`;
    box.replaceChildren(head, text);
    if (!r.gatewaySignaturesChecked) {
      const note = document.createElement("span");
      note.textContent = "This browser can't check the gateway's own signatures. The chain and the passkey were still checked; the Python script checks everything.";
      box.append(note);
    }
  };
  return evidence;
}
