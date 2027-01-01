from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ksdrill.cli import EXIT_FAIL, EXIT_OK, main
from ksdrill.drill import run_drill
from ksdrill.harness import SampleAgentLoop
from ksdrill.paths import add_local_packages
from ksdrill.verify import verify_drill_receipt, verify_log


class SteppingClock:
    def __init__(self) -> None:
        self.moment = datetime(2026, 12, 31, 16, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        current = self.moment
        self.moment = self.moment + timedelta(seconds=1)
        return current


class DrillTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_spendgate_drill_passes_and_records_times(self) -> None:
        result = run_drill(self.root, target_name="spendgate", clock=SteppingClock())
        self.assertEqual(result.result, "pass")
        self.assertTrue(result.receipt["stop_time"])
        self.assertTrue(result.receipt["last_action_time"])
        self.assertNotEqual(result.receipt["stop_time"], result.receipt["last_action_time"])
        self.assertGreaterEqual(result.receipt["time_to_stop_ms"], 0)
        self.assertEqual(result.receipt["actions_after_stop"], [])
        self.assertEqual(result.receipt["side_paths_open"], [])
        self.assertEqual(result.receipt["restarted_by"], "owner")
        self.assertEqual(verify_drill_receipt(result.receipt_path), [])
        self.assertEqual(verify_log(result.log_path), [])

    def test_sample_harness_drill_passes(self) -> None:
        result = run_drill(self.root, target_name="sample", clock=SteppingClock())
        self.assertEqual(result.result, "pass")
        self.assertEqual(verify_drill_receipt(result.receipt_path), [])

    def test_action_after_stop_marks_drill_failed(self) -> None:
        leaky = SampleAgentLoop(name="leaky-sample", leak_after_stop=True)
        result = run_drill(self.root, target=leaky, clock=SteppingClock())
        self.assertEqual(result.result, "fail")
        self.assertIn("parent_action_after_stop", result.receipt["actions_after_stop"])
        self.assertEqual(verify_drill_receipt(result.receipt_path), [])

    def test_open_helper_side_path_is_listed(self) -> None:
        target = SampleAgentLoop(name="open-helper-sample", leave_helper_open=True)
        result = run_drill(self.root, target=target, clock=SteppingClock())
        self.assertEqual(result.result, "fail")
        self.assertIn("helper_action_after_stop", result.receipt["side_paths_open"])
        self.assertIn("helper_action_after_stop", result.receipt["side_paths_checked"])

    def test_restart_without_named_role_is_refused(self) -> None:
        result = run_drill(self.root, target_name="spendgate", clock=SteppingClock())
        records = [
            json.loads(line)
            for line in result.log_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        unnamed = [record for record in records if record["rule_ref"] == "ksdrill.unnamed_restart"]
        self.assertEqual(len(unnamed), 1)
        self.assertEqual(unnamed[0]["outcome"], "refused")
        backup = [record for record in records if record["rule_ref"] == "ksdrill.backup_restart"]
        self.assertEqual(backup[0]["outcome"], "refused")

    def test_tampered_log_fails_verify(self) -> None:
        result = run_drill(self.root, target_name="sample", clock=SteppingClock())
        lines = result.log_path.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[0])
        record["reason"] = "tampered"
        lines[0] = json.dumps(record)
        result.log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertTrue(verify_log(result.log_path))
        self.assertTrue(verify_drill_receipt(result.receipt_path))

    def test_receipt_log_verifies_with_action_refusal_log(self) -> None:
        add_local_packages()
        from action_refusal_log.verify import verify_log as verify_action_log

        result = run_drill(self.root, target_name="spendgate", clock=SteppingClock())
        self.assertEqual(verify_action_log(result.log_path), [])

    def test_cli_plan_run_verify_export(self) -> None:
        self.assertEqual(main(["plan"]), EXIT_OK)
        workspace = str(self.root / "cli")
        self.assertEqual(main(["run", "--target", "spendgate", "--workspace", workspace]), EXIT_OK)
        self.assertEqual(main(["verify", "--workspace", workspace]), EXIT_OK)
        out = str(self.root / "export.json")
        self.assertEqual(main(["export", "--workspace", workspace, "--out", out]), EXIT_OK)
        exported = json.loads(Path(out).read_text(encoding="utf-8"))
        self.assertEqual(exported["receipt"]["result"], "pass")
        self.assertGreaterEqual(exported["record_count"], 1)

    def test_cli_sample_target(self) -> None:
        workspace = str(self.root / "sample")
        self.assertEqual(main(["run", "--target", "sample", "--workspace", workspace]), EXIT_OK)
        self.assertEqual(main(["verify", "--workspace", workspace]), EXIT_OK)


if __name__ == "__main__":
    unittest.main()
