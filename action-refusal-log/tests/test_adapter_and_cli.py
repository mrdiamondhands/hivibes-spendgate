from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from action_refusal_log.adapter import SpendgateMirror
from action_refusal_log.cli import EXIT_FAIL, EXIT_OK, main
from action_refusal_log.log import ActionRefusalLog
from action_refusal_log.verify import verify_log

REPO_ROOT = Path(__file__).resolve().parents[2]
SPENDGATE_SRC = REPO_ROOT / "src"


class AdapterAndCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = self.root / "actions.jsonl"
        self.log = ActionRefusalLog(self.path)
        self.mirror = SpendgateMirror(self.log)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_adapter_mirrors_spendgate_decision_dict(self) -> None:
        record = self.mirror.mirror(
            {
                "decision": "blocked_by_cap",
                "reason_code": "daily_cap",
                "reason": "request would exceed a human-set cap",
                "agent_id": "buyer",
                "action": "pay-invoice",
                "actor_id": None,
            }
        )
        self.assertEqual(record["outcome"], "blocked_by_cap")
        self.assertEqual(record["rule_ref"], "spendgate.daily_cap")
        self.assertEqual(record["reason"], "request would exceed a human-set cap")
        self.assertEqual(verify_log(self.path), [])

    def test_adapter_records_who_approved(self) -> None:
        record = self.mirror.mirror(
            {
                "decision": "approved",
                "reason_code": "human_approved",
                "reason": "human_approved",
                "agent_id": "buyer",
                "action": "pay-invoice",
                "actor_id": "owner",
            }
        )
        self.assertEqual(record["outcome"], "approved")
        self.assertEqual(record["approver_role"], "owner")

    def test_adapter_mirrors_live_spendgate_check(self) -> None:
        sys.path.insert(0, str(SPENDGATE_SRC))
        from spendgate.config import example_config
        from spendgate.engine import SpendGate
        from spendgate.identity import hash_token, new_token

        config_path = self.root / "spendgate.json"
        buyer_token, owner_token = new_token(), new_token()
        config = example_config()
        config["identity_hashes"] = {"buyer": hash_token(buyer_token), "owner": hash_token(owner_token)}
        config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        gate = SpendGate(config_path, self.root / "gate-state")
        gate.initialize()
        allowed = gate.check("buyer", "pay-invoice", 100, "USD", "office-supplies", identity_token=buyer_token)
        blocked = gate.check("buyer", "pay-invoice", 20000, "USD", "office-supplies", identity_token=buyer_token)
        held = gate.check("buyer", "pay-invoice", 100, "USD", "new-vendor", identity_token=buyer_token)
        approved = gate.approve(held.hold_id, "owner", identity_token=owner_token)
        self.mirror.mirror(allowed)
        self.mirror.mirror(blocked)
        self.mirror.mirror(held)
        mirrored_approval = self.mirror.mirror(
            {**approved.to_dict(), "actor_id": "owner"}
        )
        outcomes = [record["outcome"] for record in self.log.records()]
        self.assertEqual(outcomes, ["done", "blocked_by_cap", "held_for_approval", "approved"])
        self.assertEqual(mirrored_approval["approver_role"], "owner")
        self.assertEqual(verify_log(self.path), [])

    def test_cli_append_verify_export_and_flag(self) -> None:
        log = str(self.path)
        self.assertEqual(
            main(
                [
                    "append",
                    "--log",
                    log,
                    "--agent",
                    "buyer",
                    "--action",
                    "pay-invoice",
                    "--outcome",
                    "done",
                    "--reason",
                    "within policy",
                    "--rule-ref",
                    "spendgate.within_policy",
                    "--approver-role",
                    "owner",
                    "--plan",
                    "check",
                    "--plan",
                    "pay",
                ]
            ),
            EXIT_OK,
        )
        self.assertEqual(main(["verify", log]), EXIT_OK)
        csv_path = str(self.root / "out.csv")
        json_path = str(self.root / "out.json")
        self.assertEqual(main(["export", "--log", log, "--format", "csv", "--out", csv_path]), EXIT_OK)
        self.assertEqual(main(["export", "--log", log, "--format", "json", "--out", json_path]), EXIT_OK)
        self.assertEqual(main(["verify", csv_path]), EXIT_OK)
        self.assertEqual(main(["verify", json_path]), EXIT_OK)
        self.assertEqual(main(["flag-secrets", "sk-testkey12345678"]), EXIT_FAIL)
        self.assertEqual(main(["flag-secrets", "office-supplies"]), EXIT_OK)


if __name__ == "__main__":
    unittest.main()
