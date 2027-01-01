from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from action_refusal_log.export import export_csv, export_json
from action_refusal_log.log import OUTCOMES, ActionRefusalLog, LogError
from action_refusal_log.secrets import flag_secret_patterns
from action_refusal_log.verify import verify_log


class ActionRefusalLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = self.root / "actions.jsonl"
        self.log = ActionRefusalLog(self.path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _append(self, outcome: str, **overrides: object) -> dict:
        payload = {
            "agent_id": "buyer",
            "requested_action": "pay-invoice",
            "outcome": outcome,
            "reason": f"test {outcome}",
            "rule_ref": f"rule.{outcome}",
            "approver_role": "owner" if outcome in {"approved", "declined", "done"} else None,
            "plan": ["check cap", "ask human", "pay"],
        }
        payload.update(overrides)
        return self.log.append(**payload)  # type: ignore[arg-type]

    def test_each_outcome_writes_and_verifies(self) -> None:
        for outcome in OUTCOMES:
            record = self._append(outcome)
            self.assertEqual(record["outcome"], outcome)
            self.assertEqual(record["reason"], f"test {outcome}")
            self.assertIn("timestamp", record)
            self.assertTrue(record["record_hash"])
        self.assertEqual(verify_log(self.path), [])
        outcomes = [record["outcome"] for record in self.log.records()]
        self.assertEqual(outcomes, list(OUTCOMES))

    def test_edited_record_fails(self) -> None:
        self._append("done")
        self._append("refused")
        lines = self.path.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[0])
        record["reason"] = "changed after the fact"
        lines[0] = json.dumps(record)
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        errors = verify_log(self.path)
        self.assertTrue(any("record_hash" in error for error in errors))

    def test_deleted_middle_record_fails(self) -> None:
        self._append("done")
        self._append("held_for_approval")
        self._append("stopped")
        lines = self.path.read_text(encoding="utf-8").splitlines()
        del lines[1]
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        errors = verify_log(self.path)
        self.assertTrue(any("prev_hash" in error for error in errors))

    def test_reordered_records_fail(self) -> None:
        self._append("done")
        self._append("refused")
        self._append("blocked_by_cap")
        lines = self.path.read_text(encoding="utf-8").splitlines()
        lines[0], lines[1] = lines[1], lines[0]
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertTrue(verify_log(self.path))

    def test_chain_continues_across_restarts(self) -> None:
        first = self._append("done")
        reopened = ActionRefusalLog(self.path)
        second = reopened.append(
            agent_id="buyer",
            requested_action="pay-invoice",
            outcome="refused",
            reason="human declined",
            rule_ref="rule.declined",
            approver_role="owner",
        )
        self.assertEqual(second["prev_hash"], first["record_hash"])
        self.assertEqual(verify_log(self.path), [])
        self.assertEqual(len(reopened.records()), 2)

    def test_csv_export_keeps_hashes(self) -> None:
        first = self._append("done")
        second = self._append("blocked_by_cap")
        csv_path = self.root / "actions.csv"
        export_csv(self.path, csv_path)
        text = csv_path.read_text(encoding="utf-8")
        self.assertIn(first["record_hash"], text)
        self.assertIn(second["prev_hash"], text)
        self.assertIn(second["record_hash"], text)
        self.assertEqual(verify_log(csv_path), [])

    def test_json_export_verifies(self) -> None:
        self._append("done")
        self._append("stopped")
        json_path = self.root / "actions.json"
        export_json(self.path, json_path)
        self.assertEqual(verify_log(json_path), [])

    def test_secret_pattern_flag_fires_on_test_key(self) -> None:
        hits = flag_secret_patterns("use sk-testkey12345678 now")
        self.assertTrue(hits)
        with self.assertRaises(LogError):
            self.log.append(
                agent_id="buyer",
                requested_action="pay with sk-testkey12345678",
                outcome="done",
                reason="should not write",
                rule_ref="rule.secret",
            )
        self.assertFalse(self.path.exists() and self.path.read_text(encoding="utf-8").strip())

    def test_card_number_is_never_logged(self) -> None:
        with self.assertRaises(LogError):
            self.log.append(
                agent_id="buyer",
                requested_action="charge 4111111111111111",
                outcome="done",
                reason="card",
                rule_ref="rule.card",
            )
        if self.path.exists():
            self.assertNotIn("4111111111111111", self.path.read_text(encoding="utf-8"))

    def test_plugin_exposes_no_edit_or_delete(self) -> None:
        self.assertFalse(hasattr(self.log, "edit"))
        self.assertFalse(hasattr(self.log, "delete"))
        self.assertFalse(hasattr(self.log, "update"))
        self.assertFalse(hasattr(ActionRefusalLog, "edit"))
        self.assertFalse(hasattr(ActionRefusalLog, "delete"))

    def test_optional_plan_is_logged(self) -> None:
        record = self._append("done", plan=["draft invoice", "pay vendor"])
        self.assertEqual(record["plan"], ["draft invoice", "pay vendor"])
        self.assertEqual(verify_log(self.path), [])


if __name__ == "__main__":
    unittest.main()
