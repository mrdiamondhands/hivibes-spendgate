# action-refusal-log

**Status: v0.1, early, not production-tested.**

action-refusal-log is a local Python library and command-line tool. It records every action an agent took and every action it refused or was blocked from taking. Each record stores the reason, who approved when a person acted, and a timestamp.

The log is append-only and hash-chained. A free verifier checks the chain and reports tampering, deletion, and reordering. The plugin has no edit or delete call.

## What a record stores

- `event_id`
- `timestamp`
- `agent_id`
- `requested_action`
- `outcome`: `done`, `refused`, `blocked_by_cap`, `held_for_approval`, `stopped`, and, when mirroring spendgate, `approved`, `declined`, or `restarted`
- `reason`
- `rule_ref`
- `approver_role`
- optional `plan`, the agent's subtasks
- `prev_hash`
- `record_hash`

Hashes use the same canonical JSON and SHA-256 rules as spendgate, so both logs can be checked the same way.

## Secrets and card numbers

Do not put secrets, passwords, API keys, or card numbers in any field. The logger refuses those values and does not write them. `flag-secrets` reports common secret patterns, including a test key such as `sk-testkey12345678`.

## Install from this folder

Python 3.10 or newer. No third-party packages. This project is not published to a package registry.

```bash
cd action-refusal-log
export PYTHONPATH=src
python3 -m unittest discover -s tests -t . -v
```

## CLI

```bash
python3 -m action_refusal_log append --log actions.jsonl \
  --agent buyer --action pay-invoice --outcome done \
  --reason "within policy" --rule-ref spendgate.within_policy

python3 -m action_refusal_log verify actions.jsonl
python3 -m action_refusal_log export --log actions.jsonl --format json --out actions.json
python3 -m action_refusal_log export --log actions.jsonl --format csv --out actions.csv
python3 -m action_refusal_log flag-secrets "sk-testkey12345678"
```

CSV and JSON exports keep `prev_hash` and `record_hash`.

## Mirror spendgate decisions

```python
from action_refusal_log import ActionRefusalLog, SpendgateMirror

log = ActionRefusalLog("actions.jsonl")
mirror = SpendgateMirror(log)
mirror.mirror(decision, plan=["check cap", "pay vendor"])
```

See `examples/mirror_spendgate.py`. spendgate `allowed` is stored as `done`. Other spendgate decisions keep their names.

## Release checksums

`SHA256SUMS` lists SHA-256 hashes for the v0.1 source files and `dist/action-refusal-log-0.1.0.tar.gz`.

```bash
python3 scripts/write_sha256sums.py
sha256sum -c SHA256SUMS
```

## Limits of v0.1

- The log records what was entered. It does not decide whether the action was right.
- A hash chain shows later edits, deletions, and reordering. It does not replace a head hash kept somewhere else.
- This is an early local tool. It has not been production-tested.

## License

MIT License. Copyright (c) 2026-2027 Hi Vibes LLC. See `LICENSE`.

[Hi Vibes LLC](https://hivibesllc.com) · [Source on GitHub](https://github.com/mrdiamondhands/hivibes-spendgate/tree/main/action-refusal-log)
