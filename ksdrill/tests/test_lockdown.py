from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ksdrill.cli import EXIT_OK, main
from ksdrill.lockdown import run_lockdown_drill
from ksdrill.verify import verify_drill_receipt


class LockdownTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_lockdown_drill_passes_and_seals_record(self) -> None:
        result = run_lockdown_drill(self.root, timeout_seconds=2)
        self.assertEqual(result.result, "pass")
        self.assertFalse(result.report["queued_task_ran_after_stop"])
        self.assertTrue(result.report["self_disable_blocked"])
        self.assertEqual(result.report["unconfirmed"], [])
        for agent in result.report["agents"].values():
            self.assertTrue(agent["confirmed"])
            self.assertFalse(agent["after_stop_ran"])
            self.assertFalse(agent["last_successful_call_after_stop"])
            self.assertGreaterEqual(agent["time_to_stop_ms"], 0)
        sealed = json.loads(result.report_path.read_text(encoding="utf-8"))
        self.assertEqual(sealed["receipt_hash"], result.report["receipt_hash"])
        self.assertEqual(verify_drill_receipt(result.receipt_path), [])

    def test_cli_lockdown(self) -> None:
        workspace = str(self.root / "cli")
        self.assertEqual(main(["lockdown", "--workspace", workspace, "--timeout", "2"]), EXIT_OK)


if __name__ == "__main__":
    unittest.main()
