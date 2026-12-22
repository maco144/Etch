# PLC approval demo

An AI agent proposes a machine setpoint change. A person signs for it. Only then does the machine move,
and anyone can check afterwards that it happened in that order.

```bash
pip install -e ".[qr]"
python -m examples.plc_approval.server      # from the repo root, then open http://localhost:8200
```

To sign on a phone by QR code, add `--assent https://assent.to`. The encrypted document and its hashes then
go to that server and stay on its chain permanently.

## What to click

1. **Let the agent propose a change.** The proposal goes on the chain, and a PDF goes out for signature.
2. **Have the agent write anyway.** The gateway refuses and records the attempt.
3. **Open and sign.** Draw a signature, then Review & Finish, then Finish & Publish. The setpoint steps up.
4. **Change it at the panel.** This writes straight to the PLC. The gateway can't stop it, but it records it.
5. **Check the log**, then edit a number or delete the newest record and check again.

Then check the downloaded file on another machine. It needs only Python and `cryptography`:

```bash
python verify.py evidence.json --root <the root shown on the page>
```

## What is real

| Real | Simulated |
|---|---|
| Modbus TCP reads and writes | The oven behind them |
| Assent encryption, signing page and signed PDF | The agent, which is a fixed script |
| Etch chain, ed25519 signatures, offline check | |

## What it proves, and what it doesn't

- **Proves:** the value written is the value in the document that came back signed, the approval was recorded
  before the write, and no record was edited, removed or reordered up to the root you hold.
- **The root has to leave the plant.** Without it, whoever runs the gateway can cut records off the end and the
  file still checks out. Etch does not publish roots anywhere by itself yet.
- **The signer's name is typed, not verified.** The link is what authorizes signing.
- **The gateway is not a firewall.** Modbus has no authentication, so a real plant must also block other writers.
- **Not a safety system.** Don't connect it to real equipment.
