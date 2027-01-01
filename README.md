# spendgate

**Status: v0.1, early, not production-tested.**

spendgate is a local library and command-line tool that sits in front of an AI agent's spending. Payment code asks spendgate before money moves. spendgate answers GO, ASK_HUMAN, or STOP, and writes the decision to a hash-chained log.

It does not process payments, store cards, or call a payment provider.

## The three controls

1. **Caps the agent cannot raise.** A human sets daily and monthly limits in a local config file. A request that would go over either limit is blocked. spendgate warns when a spend would reach 80% of a cap. Auto top-up is off by default, and v0.1 never raises a cap on its own.
2. **Human approval before money moves.** A request to a new payee, or above a set amount, is held. A named human approves or declines it with a CLI command. An approval code works once and then expires.
3. **STOP that fails closed.** One STOP call blocks further spend decisions. A backup stopper can press STOP and cannot restart. Only a named owner can restart, and that restart is logged. If config, state, or the log cannot be trusted, the answer is STOP, never GO.

Helper and sub-agents inherit the parent's caps, approval rules, and STOP. A helper does not get a fresh budget.

## What gets logged

Every decision is appended to `decisions.jsonl`:

- `allowed`
- `blocked_by_cap`
- `held_for_approval`
- `approved`
- `declined`
- `stopped`

Owner restarts are logged as `restarted`. Each record carries `prev_hash` and `record_hash` (SHA-256 over canonical JSON). `spendgate verify` checks the chain. The same decisions are also exported as receipt format v1 so the free sha256-compliance-receipts verifier can read them.

Do not put secrets, passwords, API keys, or card numbers in agent id, action, payee, or any other field. spendgate refuses those requests and does not write the sensitive value to the log.

## Install from this repository

Python 3.10 or newer. No third-party packages. This project is not published to a package registry.

```bash
export PYTHONPATH=src
python3 -m spendgate init
python3 -m unittest discover -s tests -t . -v
```

## Configure

Edit `spendgate.json`. Only a human should change caps, approvers, owners, and known payees. Amounts are integer minor units (cents for USD).

```json
{
  "owner_ids": ["owner"],
  "backup_stopper_ids": ["backup"],
  "approver_ids": ["owner"],
  "currency": "USD",
  "daily_cap_minor": 10000,
  "monthly_cap_minor": 50000,
  "approval_threshold_minor": 2500,
  "auto_top_up": false,
  "known_payees": ["office-supplies"],
  "agents": {
    "buyer": {"parent_id": null},
    "buyer-helper": {"parent_id": "buyer"}
  }
}
```

A missing amount, currency, payee, or action never returns GO. The request is held for a human.

## CLI

```bash
python3 -m spendgate check --agent buyer --action pay-invoice \
  --amount-minor 500 --currency USD --payee office-supplies

python3 -m spendgate pending
python3 -m spendgate approve HOLD_ID --by owner
python3 -m spendgate decline HOLD_ID --by owner

python3 -m spendgate stop --by owner
python3 -m spendgate stop --by backup
python3 -m spendgate restart --by owner

python3 -m spendgate verify
python3 -m spendgate export-receipts
```

Exit codes for `check`: `0` GO, `10` ASK_HUMAN, `20` STOP.

## Library and adapter

```python
from spendgate import GateAdapter, SpendGate, SpendRequest

gate = SpendGate("spendgate.json", ".spendgate")
gate.initialize()
adapter = GateAdapter(gate)

decision = adapter.authorize(
    SpendRequest("buyer", "pay-invoice", 500, "USD", "office-supplies")
)
if decision.verdict == "GO":
    pass  # payment code may run
```

See `examples/agent_spend.py` for a full call path. The example uses a fake payment function and does not move money.

## Release checksums

`SHA256SUMS` lists SHA-256 hashes for the v0.1 source files and `dist/spendgate-0.1.0.tar.gz`. Rebuild and check them with:

```bash
python3 scripts/write_sha256sums.py
sha256sum -c SHA256SUMS
```

## Limits of v0.1

- No real payment processing, card storage, or network calls to payment providers.
- No dashboard and no hosted service.
- Caps and approvals are only as strong as the machine and config file the human controls.
- A hash chain shows later edits, deletions, and reordering. It does not replace a head hash kept somewhere else.
- This is an early local tool. It has not been production-tested.

## Related package

`action-refusal-log/` is a separate append-only log of actions an agent took, refused, or was blocked from taking. It can mirror spendgate decisions. See that folder's README.

`ksdrill/` runs a local STOP drill against spendgate and a sample agent loop, then writes a pass or fail receipt in the action-refusal-log format.

`dispute-case-file/` assembles one dispute into a hash-chained case file. A named human records any finding. It is not legal advice, not arbitration, and makes no rulings.

## License

Apache License 2.0. Copyright 2026 Hi Vibes LLC. See `LICENSE` and `NOTICE`.
