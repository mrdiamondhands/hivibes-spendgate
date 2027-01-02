# Changelog

## 0.3.0 (2027-01-02)

Fleet roll call, confirmed fleet-wide stop, two-person restart, and a monthly lockdown drill.

- Added `rollcall`: compare the fleet register of expected agents with agents actually seen. The scheduled interval is configurable from 15 to 60 minutes. An unregistered agent, or a held or stopped agent that shows activity, is paused and logged. An emergency recount runs after any stop or outage, including the fallback-stop path. Each count is written to the decision log, or to the fallback channel if the log is damaged.
- Added fleet-wide stop with per-agent confirmation. One command stops every registered agent, waits for each confirmation up to a timeout, and returns the confirmed and unconfirmed lists. STOP takes effect before logging. Unconfirmed agents are quarantined. The CLI exits nonzero if any agent did not confirm.
- Restart now requires two distinct signers: a reviewer and the owner. The owner remains the only restart authority. Each signer uses a separate HMAC-SHA256 key. Both signatures bind to a hash of the exact configuration that was reviewed. Restart is rejected if the same identity signs twice, a signature is missing, the config changed after review, or the reviewer is the identity that collected the incident evidence. The collector is recorded on stop. Restart stays fail-closed when the log is damaged.
- Added `ksdrill lockdown`: a monthly timed fleet-wide stop drill against test agents. It records time to stop, confirmations, whether any queued task ran after the stop, a check that an agent cannot disable or alter its own stop, and the time to each agent's last successful call after the stop. The drill writes a sealed record.
- Upgrade advisory for 0.2.1: if you are still on a release before 0.2.1, upgrade through 0.2.1 or later before installing 0.3.0. Version 0.2.1 made identity checks required by default and grants the urgent lane only from operator config. Replace placeholder identity hashes, and set `"require_identity": false` only for local tests and demos.

## 0.2.2 (2027-01-01)

Stop never depends on the log.

- STOP is on a separate channel from the decision log. A damaged, missing, unreadable, unwritable, or truncated log does not block STOP.
- STOP takes effect first: the agent is halted and later actions are refused. The decision log is written afterward.
- If the main log cannot take the stop event, the event is appended to `stop-fallback.jsonl`, a separate hash-chained record. The stop result includes a warning, and the CLI returns status `21`.
- Restart stays fail-closed. A missing or damaged decision log, or a fallback stop record, blocks restart until human review. Spend checks also fail closed when the decision log is missing.
- Added tests for STOP with a corrupted log, a missing log, a read-only log, and a truncated chain.
- `ksdrill stop-test-damaged-log` demonstrates STOP under a damaged decision log.

## 0.2.1 (2027-01-01)

Hardened urgent-lane authorization; identity required by default.

- Hardened urgent-lane authorization: the urgent lane is now granted only by operator config (`urgent_lane_agent_ids`, `urgent_lane_tools`), never by a value supplied with the call.
- Identity checks are now on by default. Set `"require_identity": false` explicitly to opt out for local tests and demos.
- Queued jobs no longer save identity tokens in `state.json`.
- The MCP proxy refuses non-tool methods while its agent is stopped, apart from read-only protocol methods.
- Added regression tests for each change.
- The bundled example configs now require identity and contain documented placeholder identity hashes. The example scripts generate throwaway demo tokens.
- The payment adapter GateAdapter accepts operator-bound identity tokens.
