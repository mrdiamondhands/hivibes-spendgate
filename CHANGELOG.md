# Changelog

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
