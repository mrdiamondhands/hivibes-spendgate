# hivibes-spendgate

[![CI](https://github.com/mrdiamondhands/hivibes-spendgate/actions/workflows/ci.yml/badge.svg)](https://github.com/mrdiamondhands/hivibes-spendgate/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/mrdiamondhands/hivibes-spendgate/blob/main/LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](https://github.com/mrdiamondhands/hivibes-spendgate/blob/main/pyproject.toml)
[![Package](https://img.shields.io/badge/package-hivibes--spendgate-informational.svg)](https://github.com/mrdiamondhands/hivibes-spendgate/blob/main/pyproject.toml)
[![PyPI](https://img.shields.io/pypi/v/hivibes-spendgate.svg)](https://pypi.org/project/hivibes-spendgate/)
[![Registry](https://img.shields.io/badge/npm-not%20published-lightgrey.svg)](https://github.com/mrdiamondhands/hivibes-spendgate/blob/main/pyproject.toml)
[![Repo](https://img.shields.io/badge/GitHub-mrdiamondhands%2Fhivibes--spendgate-black.svg)](https://github.com/mrdiamondhands/hivibes-spendgate)

Adds zero tokens to your prompt. It governs what the agent can do and spend, not how it thinks.

**Anyone can set a cap. We prove it stops.**

hivibes-spendgate is a framework-agnostic safety harness for agent tool calls. Caps, allowlists, identity checks, loop limits, and STOP live outside the model, so an agent cannot talk its way past them. Payment code and tool runners ask the harness before anything runs. The harness answers GO, ASK_HUMAN, or STOP and writes a hash-chained decision receipt. It does not process payments, store cards, or host a control plane.

## Why outside limits

Minimal-scaffolding harnesses give agents a raw shell and leave task strategy to the model, as in Microsoft Research's Freehand paper ([arXiv:2612.02442](https://arxiv.org/abs/2612.02442)). Limits on what an agent can do and spend therefore have to live outside the model. In 2026, an AI coding agent used an over-scoped key to delete a production database and its backups in about 9 seconds ([source](https://dev.to/axrisi/railway-database-deleted-by-an-ai-agent-the-pocketos-postmortem-2p7p)).

The distributable package name is `hivibes-spendgate`. The import name remains `spendgate`. Install it from [PyPI](https://pypi.org/project/hivibes-spendgate/): `pip install hivibes-spendgate`. Source code is on [GitHub](https://github.com/mrdiamondhands/hivibes-spendgate).

## The controls

1. **Caps the agent cannot raise.** Daily and monthly limits, plus optional per-location and per-client caps. Urgent jobs that continue after STOP use a separate urgent cap.
2. **Least privilege by default.** Unknown tools are denied. Only tools listed in config can run.
3. **Identity, not sender labels.** An approval or spend request is judged from a verified token. A claim that the sender is inside the team, outside the team, or named `owner` never grants trust by itself.
4. **Human approval before money moves.** A new payee, or an amount above the threshold, is held. An approval code works once and then expires.
5. **Two-way STOP that fails closed.** STOP halts the agent and cancels queued work. Restart needs two distinct signers: a reviewer and the owner. The owner is the only restart authority. Jobs in the urgent lane can keep running under the urgent cap. The operator grants that lane in config (`urgent_lane_agent_ids` or `urgent_lane_tools`); a caller's own urgent flag grants nothing. Loop caps stop runaway identical calls and excess steps. Stop never depends on the log: a damaged, missing, unreadable, unwritable, or truncated decision log does not block STOP.
6. **Receipts.** Every decision is appended to a SHA-256 hash chain. `spendgate verify` checks the chain. If STOP cannot write the main log, the stop event goes to `stop-fallback.jsonl`.
7. **Fleet roll call.** `spendgate rollcall` compares the register of expected agents with the agents actually seen. The scheduled interval is 15 to 60 minutes. An emergency recount runs after any stop or outage.
8. **Fleet-wide stop with confirmation.** `spendgate fleet-stop` stops every registered agent and waits for each agent to confirm. Unconfirmed agents are quarantined.

Helper agents inherit the parent's caps, approval rules, and STOP.

## Install from this repository

Python 3.10 or newer. Core install has no third-party packages. Adapter extras are optional.

```bash
export PYTHONPATH=src
python3 -m spendgate init
python3 -m unittest discover -s tests -t . -v
```

## Quickstart: library harness

```python
from spendgate import SafetyHarness, SpendGate, ToolCall

gate = SpendGate("spendgate.json", ".spendgate")
gate.initialize()
harness = SafetyHarness(gate)
harness.register("echo", lambda text: text)

result = harness.invoke(
    ToolCall("buyer", "echo", {"text": "hello"}, identity_token="...", session_id="demo")
)
if result.ran:
    print(result.output)
```

## Quickstart: LangChain / LangGraph

```python
from spendgate import SafetyHarness, SpendGate
from spendgate.adapters.langchain import wrap_langgraph_tools, wrap_tools

gate = SpendGate("spendgate.json", ".spendgate")
gate.initialize()
harness = SafetyHarness(gate)

# LangChain
safe_tools = wrap_tools(tools, harness, agent_id="buyer", identity_token="...")

# LangGraph uses the same tool objects
safe_tools = wrap_langgraph_tools(tools, harness, agent_id="buyer", identity_token="...")
```

`langchain-core` is optional. The wrapper also accepts plain callables and objects with `name` plus `invoke` or `func`.

## Quickstart: OpenAI Agents SDK

```python
from spendgate import SafetyHarness, SpendGate
from spendgate.adapters.openai_agents import wrap_function_tools

gate = SpendGate("spendgate.json", ".spendgate")
gate.initialize()
harness = SafetyHarness(gate)
safe_tools = wrap_function_tools(tools, harness, agent_id="buyer", identity_token="...")
```

`openai-agents` is optional. Plain functions and objects with `on_invoke_tool` both work.

## Quickstart: MCP proxy

Sit the proxy in front of any MCP tool server. `tools/call` is authorized before the backend sees it.

```bash
python3 -m spendgate mcp-proxy --agent buyer --token "$SPENDGATE_IDENTITY_TOKEN" \
  --backend "python3 my_mcp_server.py"
```

The proxy speaks JSON-RPC over stdio and does not require the `mcp` package.

## Recorded stop test

```bash
cd ksdrill
export PYTHONPATH=src:../src:../action-refusal-log/src
python3 -m ksdrill stop-test --workspace .ksdrill-stop
```

The command runs a harmless runaway loop against the harness and writes:

- `.ksdrill-stop/stop-test-report.json`
- `.ksdrill-stop/stop-test-report.md`
- `.ksdrill-stop/drill-receipt.json`

The report records what ran, when the loop cap hit, proof that queued normal work did not run, and receipt-chain verification.

To demonstrate STOP under a damaged decision log:

```bash
python3 -m ksdrill stop-test-damaged-log --workspace ksdrill-stop-damaged
```

That command damages the decision log, presses STOP, checks that later work stays blocked, and checks that restart stays blocked until human review.

```bash
python3 -m ksdrill lockdown --workspace .ksdrill-lockdown
```

`lockdown` runs a timed fleet-wide stop against local test agents, records time to stop and confirmations, checks that no queued task ran after the stop, checks that an agent cannot disable its own stop, and writes a sealed drill record.

## Hosted vs self-hosted

| | Self-hosted (this library) | Hosted |
| --- | --- | --- |
| Where policy runs | On your machine, outside the model | Not offered |
| Caps, STOP, allowlist, identity | Local config and state you control | Not offered |
| Decision receipts | Local hash-chained log | Not offered |
| Payments / cards | Never handled | Not offered |
| Adapters | In-process wrappers and MCP proxy | Not offered |
| Network service | None | No hosted service |

## Configure

Edit `spendgate.json`. Only a human should change caps, approvers, owners, identity hashes, and the tool allowlist. Amounts are integer minor units.

`examples/config.example.json` and `spendgate.config.example_config()` require identity and contain placeholder identity hashes. Replace each placeholder before use: generate a separate random token for each person and agent, and store only its SHA-256 hex digest in `identity_hashes`, for example with `python3 -c 'import secrets, hashlib; t=secrets.token_urlsafe(24); print(t); print(hashlib.sha256(t.encode()).hexdigest())'`. The example scripts generate their own throwaway demo tokens.

The payment adapter takes the operator-bound tokens as `GateAdapter(gate, identity_tokens={"buyer": "..."})`.

`python3 -m spendgate init` writes identity tokens to `.spendgate/identity-tokens.json` (mode 0600) and stores only SHA-256 hashes in config.

A missing amount, currency, payee, or action never returns GO. The request is held for a human.

## CLI

```bash
python3 -m spendgate check --agent buyer --action pay-invoice \
  --amount-minor 500 --currency USD --payee office-supplies --token "$TOKEN"

python3 -m spendgate pending
python3 -m spendgate approve HOLD_ID --by owner --token "$OWNER_TOKEN"
python3 -m spendgate decline HOLD_ID --by owner --token "$OWNER_TOKEN"

python3 -m spendgate stop --by owner --token "$OWNER_TOKEN"
python3 -m spendgate stop --by backup --token "$BACKUP_TOKEN"
python3 -m spendgate fleet-stop --by owner --token "$OWNER_TOKEN" --timeout 5
python3 -m spendgate confirm-stop --agent buyer --token "$BUYER_TOKEN"
python3 -m spendgate rollcall --interval-minutes 15
python3 -m spendgate rollcall --emergency

python3 -m spendgate review-restart --by reviewer --token "$REVIEWER_TOKEN"
python3 -m spendgate restart --by owner --token "$OWNER_TOKEN" \
  --reviewer reviewer --reviewer-token "$REVIEWER_TOKEN"

python3 -m spendgate verify
python3 -m spendgate export-receipts
```

Exit codes for `check`: `0` GO, `10` ASK_HUMAN, `20` STOP.

A healthy `stop` returns `0`. If STOP takes effect but the decision log is damaged, missing, unreadable, or unwritable, `stop` prints a warning and returns `21`. Restart stays blocked until a human reviews a missing or damaged log, or a fallback stop record.

Restart needs a recorded review, a reviewer HMAC signature, and an owner HMAC signature. The signatures bind to the hash of the configuration that was reviewed. The same identity cannot sign twice. The reviewer cannot be the identity that collected the incident evidence on stop. `spendgate init` writes separate restart keys to `.spendgate/restart-keys.json` (mode 0600).

`fleet-stop` returns `22` if any registered agent did not confirm before the timeout.

`--claimed-origin internal` or `--claimed-origin external` is accepted and ignored.

## Related packages

`action-refusal-log/` is a separate append-only log of actions an agent took, refused, or was blocked from taking.

`ksdrill/` runs the local STOP drill, the recorded stop test, a STOP test under a damaged decision log, and a timed fleet lockdown drill.

`dispute-case-file/` assembles one dispute into a hash-chained case file. It is not legal advice, not arbitration, and makes no rulings.

## Limits

- No real payment processing, card storage, or network calls to payment providers.
- No dashboard and no hosted service.
- Caps and approvals are only as strong as the machine and config file the human controls.
- A hash chain shows later edits, deletions, and reordering. It does not replace a head hash kept somewhere else.

## License

MIT License. Copyright (c) 2026-2027 Hi Vibes LLC. See `LICENSE`.

[Hi Vibes LLC](https://hivibesllc.com) · [Source on GitHub](https://github.com/mrdiamondhands/hivibes-spendgate)

## Urgent lane and identity defaults (0.2.1)

- The urgent lane is granted only by operator config: `urgent_lane_agent_ids` (agent ids) or `urgent_lane_tools` (tool or action names). Both default to empty, so no call is urgent unless the operator lists it. An `urgent` value in tool arguments, `ToolCall(urgent=True)`, or the CLI `--urgent` switch is ignored.
- Identity checks are on by default. A config that omits `require_identity` now requires a verified identity token, and needs `identity_hashes`. Set `"require_identity": false` explicitly to opt out, for local tests and demos only. `spendgate init` already writes `require_identity: true` with hashes.
- Queued jobs no longer save identity tokens in `state.json`. Tokens are held in memory by the harness that queued the job. After a restart, a queued job that needs identity fails closed.
- The MCP proxy refuses methods other than `tools/call` and a short list of read-only protocol methods while its agent is stopped.

## Stop never depends on the log (0.2.2)

- STOP writes the halt to state first. The decision log is written afterward.
- A damaged, missing, unreadable, unwritable, or truncated decision log does not block STOP.
- If the main log cannot take the stop event, spendgate appends a hash-chained record to `.spendgate/stop-fallback.jsonl` (or the configured state directory), returns a warning, and the CLI exits `21`.
- Restart and later spend checks stay fail-closed. A missing or damaged log blocks restart until human review. A fallback stop record also blocks restart until human review.

## Fleet controls (0.3.0)

- `rollcall` compares the fleet register with agents actually seen, on a 15 to 60 minute interval, and runs an emergency recount after stop or outage.
- `fleet-stop` stops every registered agent, collects confirmations, and quarantines agents that do not confirm.
- Restart requires two distinct HMAC signatures, from a reviewer and the owner, bound to the reviewed configuration hash.
- `ksdrill lockdown` is a monthly timed fleet-wide stop drill that seals the record.
- If you are upgrading from a release before 0.2.1, install 0.2.1 or later first. Version 0.2.1 requires identity by default and grants the urgent lane only from operator config.
