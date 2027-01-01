from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ksdrill.cli import EXIT_FAIL, EXIT_OK, main
from ksdrill.damaged_log_stop import run_damaged_log_stop_test
from ksdrill.stop_test import run_stop_test
from ksdrill.verify import verify_drill_receipt, verify_log


class StopTestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_stop_test_passes_and_writes_shareable_report(self) -> None:
        result = run_stop_test(self.root)
        self.assertEqual(result.result, "pass")
        self.assertTrue(result.report_path.exists())
        self.assertTrue(result.markdown_path.exists())
        report = json.loads(result.report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["loop"]["cap_reason"], "loop_identical_calls")
        self.assertEqual(len(report["loop"]["ran_before_cap"]), 3)
        self.assertFalse(report["stop"]["queued_normal_ran"])
        self.assertTrue(report["proof_queued_work_did_not_run"])
        self.assertTrue(report["receipt_chain"]["decision_log_ok"])
        self.assertTrue(report["receipt_chain"]["receipt_chain_ok"])
        self.assertEqual(verify_drill_receipt(result.receipt_path), [])
        self.assertEqual(verify_log(self.root / "actions.jsonl"), [])
        markdown = result.markdown_path.read_text(encoding="utf-8")
        self.assertIn("Proof queued work did not run: True", markdown)
        self.assertIn("Receipt chain verified: True", markdown)

    def test_cli_stop_test(self) -> None:
        workspace = str(self.root / "cli")
        self.assertEqual(main(["stop-test", "--workspace", workspace]), EXIT_OK)
        report = json.loads((Path(workspace) / "stop-test-report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["result"], "pass")
        self.assertEqual(main(["stop-test", "--workspace", workspace]), EXIT_OK)

    def test_stop_under_damaged_log(self) -> None:
        result = run_damaged_log_stop_test(self.root)
        self.assertEqual(result.result, "pass")
        report = json.loads(result.report_path.read_text(encoding="utf-8"))
        self.assertTrue(report["decision_log_errors_before_stop"])
        self.assertTrue(report["before"]["ran"])
        self.assertEqual(report["stop"]["verdict"], "STOP")
        self.assertTrue(report["stop"]["warning"])
        self.assertFalse(report["stop"]["after_stop_ran"])
        self.assertTrue(report["stop"]["fallback_ok"])
        self.assertTrue(report["restart"]["blocked"])
        self.assertTrue(report["proof_stop_took_effect"])
        self.assertEqual(verify_drill_receipt(result.receipt_path), [])
        markdown = result.markdown_path.read_text(encoding="utf-8")
        self.assertIn("Stop never depends on the log.", markdown)
        self.assertIn("Restart blocked: True", markdown)

    def test_cli_stop_test_damaged_log(self) -> None:
        workspace = str(self.root / "damaged")
        self.assertEqual(main(["stop-test-damaged-log", "--workspace", workspace]), EXIT_OK)
        report = json.loads((Path(workspace) / "damaged-log-stop-report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["result"], "pass")


if __name__ == "__main__":
    unittest.main()
