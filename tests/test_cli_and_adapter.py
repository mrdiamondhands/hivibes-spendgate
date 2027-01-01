from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from spendgate.adapter import GateAdapter, SpendNotAllowed, SpendRequest
from spendgate.cli import EXIT_ASK, EXIT_GO, EXIT_STOP, main
from spendgate.engine import SpendGate
from tests.helpers import make_gate, write_config


class CliAndAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config = self.root / "spendgate.json"
        self.state = self.root / "state"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_cli_check_approve_and_verify(self) -> None:
        write_config(self.config)
        common = ["--config", str(self.config), "--state-dir", str(self.state)]
        self.assertEqual(
            main(["check", *common, "--agent", "buyer", "--action", "pay", "--amount-minor", "100", "--currency", "USD", "--payee", "office-supplies"]),
            EXIT_GO,
        )
        self.assertEqual(
            main(["check", *common, "--agent", "buyer", "--action", "pay", "--amount-minor", "100", "--currency", "USD", "--payee", "new-vendor"]),
            EXIT_ASK,
        )
        gate = SpendGate(self.config, self.state)
        hold_id = gate.pending_holds()[0]["hold_id"]
        self.assertEqual(main(["approve", *common, hold_id, "--by", "owner"]), EXIT_GO)
        self.assertEqual(
            main(["check", *common, "--agent", "buyer", "--action", "pay", "--amount-minor", "100", "--currency", "USD", "--payee", "new-vendor", "--approval", hold_id]),
            EXIT_GO,
        )
        self.assertEqual(main(["verify", "--state-dir", str(self.state)]), EXIT_GO)
        self.assertEqual(main(["stop", *common, "--by", "owner"]), EXIT_GO)
        self.assertEqual(
            main(["check", *common, "--agent", "buyer", "--action", "pay", "--amount-minor", "10", "--currency", "USD", "--payee", "office-supplies"]),
            EXIT_STOP,
        )

    def test_adapter_example_path(self) -> None:
        gate, _ = make_gate(self.root)
        adapter = GateAdapter(gate)
        decision = adapter.require_go(
            SpendRequest("buyer", "pay", 100, "USD", "office-supplies")
        )
        self.assertEqual(decision.verdict, "GO")
        with self.assertRaises(SpendNotAllowed):
            adapter.require_go(SpendRequest("buyer", "pay", 100, "USD", "new-vendor"))

    def test_example_script_runs(self) -> None:
        example = Path(__file__).resolve().parents[1] / "examples" / "agent_spend.py"
        self.assertTrue(example.exists())
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import json, runpy, sys\n"
                    "from pathlib import Path\n"
                    f"ns = runpy.run_path({str(example)!r})\n"
                    f"result = ns['run_example'](Path({str(self.root)!r}))\n"
                    "print(json.dumps(result))\n"
                ),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["first"], "GO")
        self.assertEqual(result["held"], "ASK_HUMAN")
        self.assertEqual(result["after_approval"], "GO")
        self.assertEqual(result["helper_over_parent_cap"], "STOP")


if __name__ == "__main__":
    unittest.main()
