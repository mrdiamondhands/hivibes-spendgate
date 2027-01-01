# Changelog

## 0.2.1 (2027-01-01)

Hardened urgent-lane authorization; identity required by default.

- Hardened urgent-lane authorization: the urgent lane is now granted only by operator config (`urgent_lane_agent_ids`, `urgent_lane_tools`), never by a value supplied with the call.
- Identity checks are now on by default. Set `"require_identity": false` explicitly to opt out for local tests and demos.
- Queued jobs no longer save identity tokens in `state.json`.
- The MCP proxy refuses non-tool methods while its agent is stopped, apart from read-only protocol methods.
- Added regression tests for each change.
- The bundled example configs now require identity and contain documented placeholder identity hashes. The example scripts generate throwaway demo tokens.
- The payment adapter GateAdapter accepts operator-bound identity tokens.
