# PLC code approval demo

An AI agent changes a PLC program. A person signs for the exact lines. Only then does it become the released version,
and anyone can later take a program file and ask who approved it.

See a recorded run at https://etch.locker/approval/code/.

```bash
pip install -e ".[qr]"
python -m examples.code_approval.server      # from the repo root, then open http://localhost:8200
```

To sign on a phone by QR code, add `--assent https://assent.to`. The encrypted document and its hashes then
go to that server and stay on its chain permanently.

## What to click

0. **Register an approver** (optional, but it's the strongest version). From then on only that passkey can approve.
1. **Let the agent propose a change.** It pushes a branch. The changed lines go out for signature.
2. **Have the agent push to main anyway.** Git turns the push away, and the gateway records it.
3. **Open and sign.** The gateway moves `main` to that commit, and the page shows who approved it.
4. **Edit it on the server.** Someone with server access disables the jam stop. The gateway can't prevent that, but
   the page now says nobody approved the released version.
5. **Check the log**, then edit a line of code and check again.

## Who approved this file?

Download `evidence.json` and take any copy of the program. This needs only Python and `cryptography`:

```bash
python examples/plc_approval/verify.py evidence.json --root <the root shown on the page> --program JamDetect.st
```

It says whether that exact file was ever released, who approved it and when, or that nobody did.

## What is real

| Real | Simulated |
|---|---|
| The git repo, its hook and the pushes | The agent, which is a fixed script |
| Assent encryption, signing page and signed PDF | |
| Etch chain, ed25519 signatures, offline check | |

Nothing is loaded onto a PLC. The demo ends at the released version in git.

## What it proves, and what it doesn't

- **Proves:** the full text released is the text whose changed lines the person signed for, and the approval came first.
- **The gateway refuses what the document couldn't show:** a commit that touches another file or a file mode, isn't one
  step on top of the released version, or contains hidden characters.
- **Not proven:** that the PLC is running the released version. Compare the file read back from the PLC with `--program`.
- **The commit id is the gateway's word.** The check covers the program text itself, by SHA-256. To tie it to a commit,
  run `git show <commit>:JamDetect.st | sha256sum` in the repo.
- The limits on the root and on who the signer is are the same as in the
  [setpoint demo](../plc_approval/README.md#what-it-proves-and-what-it-doesnt).
