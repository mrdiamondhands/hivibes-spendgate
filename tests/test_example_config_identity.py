"""The bundled example configs require identity and the examples still run."""

from __future__ import annotations

import io
import json
import runpy
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from spendgate.cli import main
from spendgate.config import ConfigError, example_config, load_config
from spendgate.engine import SpendGate

ROOT = Path(__file__).resolve().parents[1]


class ExampleConfigIdentityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_bundled_examples_require_identity_and_reject_placeholders(self) -> None:
        bundled = ROOT / "examples" / "config.example.json"
        data = json.loads(bundled.read_text(encoding="utf-8"))
        self.assertIs(data["require_identity"], True)
        self.assertIn("spendgate init", data["_comment_identity"])
        self.assertEqual(
            set(data["identity_hashes"]),
            {"owner", "backup", "buyer", "buyer-helper", "reviewer"},
        )
        with self.assertRaises(ConfigError) as caught:
            load_config(bundled)
        self.assertIn("placeholder", str(caught.exception))

        default = example_config()
        self.assertIs(default["require_identity"], True)
        path = self.root / "default.json"
        path.write_text(json.dumps(default), encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_config(path)

    def test_init_replaces_placeholders_with_working_hashes(self) -> None:
        path = self.root / "spendgate.json"
        state = self.root / "state"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["init", "--config", str(path), "--state-dir", str(state)]), 0)
        self.assertTrue(load_config(path).require_identity)
        tokens = json.loads((state / "identity-tokens.json").read_text(encoding="utf-8"))
        gate = SpendGate(path, state)
        self.assertEqual(
            gate.check("buyer", "pay", 100, "USD", "office-supplies", identity_token=tokens["buyer"]).verdict,
            "GO",
        )
        self.assertEqual(
            gate.check("buyer", "pay", 100, "USD", "office-supplies").reason_code,
            "identity_unverified",
        )

    def test_example_scripts_run_with_identity_required(self) -> None:
        for name, base in (
            ("agent_spend.py", ROOT / "examples"),
            ("mirror_spendgate.py", ROOT / "action-refusal-log" / "examples"),
        ):
            workspace = self.root / name
            ns = runpy.run_path(str(base / name))
            result = ns["run_example"](workspace)
            self.assertTrue(result)
            config = json.loads((workspace / "spendgate.json").read_text(encoding="utf-8"))
            self.assertIs(config["require_identity"], True)


if __name__ == "__main__":
    unittest.main()
