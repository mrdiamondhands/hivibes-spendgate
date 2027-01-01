from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from dispute_case_file.casefile import APPEAL_STATUSES, DISCLAIMER, CaseError, CaseFile
from dispute_case_file.cli import EXIT_FAIL, EXIT_OK, main
from dispute_case_file.verify import verify_case_dir, verify_export
from tests.helpers import FINDING, FrozenClock, open_case

REPO = Path(__file__).resolve().parents[2]


class CaseFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_bad_evidence_hash_is_rejected(self) -> None:
        case, _ = open_case(self.root / "case")
        with self.assertRaises(CaseError):
            case.add_evidence(source="spendgate", evidence_hash="not-a-hash", timestamp="2026-12-31T12:00:00Z")
        evidence = self.root / "evidence.jsonl"
        evidence.write_text(
            json.dumps({"record_hash": "a" * 64, "timestamp": "2026-12-31T11:00:00Z"}) + "\n",
            encoding="utf-8",
        )
        with self.assertRaises(CaseError) as caught:
            case.add_evidence(
                source="spendgate",
                evidence_hash="b" * 64,
                file_path=evidence,
            )
        self.assertIn("does not match", str(caught.exception))

    def test_timeline_sorts_by_evidence_timestamp(self) -> None:
        case, _ = open_case(self.root / "case")
        later = "c" * 64
        earlier = "d" * 64
        case.add_evidence(source="other", evidence_hash=later, timestamp="2026-12-31T15:00:00Z")
        case.add_evidence(source="other", evidence_hash=earlier, timestamp="2026-12-31T10:00:00Z")
        stamps = [item["evidence_timestamp"] for item in case.timeline()]
        self.assertEqual(stamps, ["2026-12-31T10:00:00Z", "2026-12-31T15:00:00Z"])

    def test_finding_without_reviewer_role_is_refused(self) -> None:
        case, _ = open_case(self.root / "case")
        fields = dict(FINDING)
        fields["reviewer_role"] = ""
        with self.assertRaises(CaseError) as caught:
            case.record_finding(fields)
        self.assertIn("reviewer", str(caught.exception).lower())

    def test_finding_records_only_human_entered_fields(self) -> None:
        case, _ = open_case(self.root / "case")
        record = case.record_finding(FINDING)
        for key, value in FINDING.items():
            self.assertEqual(record[key], value)
        self.assertFalse(hasattr(case, "suggest_finding"))
        self.assertFalse(hasattr(case, "decide_outcome"))
        exported = case.export_case()
        self.assertEqual(exported["finding"]["who_pays"], "operator")
        self.assertIn("makes no rulings", exported["disclaimer"])

    def test_edited_record_fails_verify(self) -> None:
        case, _ = open_case(self.root / "case")
        case.add_evidence(source="other", evidence_hash="e" * 64, timestamp="2026-12-31T12:00:00Z")
        path = case.path
        lines = path.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[0])
        record["dispute"] = "changed"
        lines[0] = json.dumps(record)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        errors = verify_case_dir(case.case_dir)
        self.assertTrue(any("record_hash" in error for error in errors))

    def test_export_round_trips(self) -> None:
        case, _ = open_case(self.root / "case")
        case.add_evidence(source="other", evidence_hash="f" * 64, timestamp="2026-12-31T12:30:00Z")
        case.record_finding(FINDING)
        exported = case.export_case()
        out = self.root / "case-export.json"
        out.write_text(json.dumps(exported, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.assertEqual(verify_export(out), [])
        reloaded = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(reloaded["head_hash"], exported["head_hash"])
        self.assertEqual(reloaded["records"], exported["records"])
        self.assertEqual(reloaded["finding"], exported["finding"])

    def test_status_values_match_override_log_enum(self) -> None:
        self.assertEqual(
            APPEAL_STATUSES,
            ("none", "requested", "under_review", "upheld", "overturned", "withdrawn"),
        )
        case, _ = open_case(self.root / "case")
        case.record_appeal(step="client", by_role="client", appeal_status="requested", note="client asks for review")
        self.assertEqual(case.export_case()["appeal_status"], "requested")
        with self.assertRaises(CaseError):
            case.record_appeal(
                step="named_human_final_say",
                by_role="owner",
                appeal_status="not-a-status",
                note="bad",
            )

    def test_appeal_steps_must_follow_the_path(self) -> None:
        case, _ = open_case(self.root / "case")
        with self.assertRaises(CaseError):
            case.record_appeal(
                step="named_human_final_say",
                by_role="owner",
                appeal_status="under_review",
                note="too early",
            )
        case.record_appeal(step="client", by_role="client", appeal_status="requested", note="please review")
        case.record_appeal(
            step="named_human_final_say",
            by_role="owner",
            appeal_status="under_review",
            note="named human recorded a final say",
        )
        case.record_appeal(
            step="counsel_or_arbitration",
            by_role="counsel",
            appeal_status="upheld",
            note="sent onward by the parties",
        )
        self.assertEqual(len(case.export_case()["appeals"]), 3)

    def test_timing_targets_72_and_24_hours(self) -> None:
        case, clock = open_case(self.root / "normal", urgent=False)
        timing = case.timing()
        self.assertEqual(timing["finding_target_hours"], 72)
        self.assertEqual(timing["finding_due_at"], "2027-01-03T12:00:00Z")
        clock.advance(hours=73)
        self.assertTrue(case.timing()["overdue"])

        urgent, urgent_clock = open_case(self.root / "urgent", urgent=True)
        self.assertEqual(urgent.timing()["finding_target_hours"], 24)
        self.assertEqual(urgent.timing()["finding_due_at"], "2027-01-01T12:00:00Z")
        urgent.record_finding(FINDING)
        urgent_clock.advance(hours=1)
        self.assertFalse(urgent.timing()["overdue"])
        self.assertFalse(urgent.timing()["finding_late"])

    def test_attach_real_spendgate_action_log_and_ksdrill_hashes(self) -> None:
        sys.path.insert(0, str(REPO / "src"))
        sys.path.insert(0, str(REPO / "action-refusal-log" / "src"))
        sys.path.insert(0, str(REPO / "ksdrill" / "src"))
        from action_refusal_log.log import ActionRefusalLog
        from ksdrill.drill import run_drill
        from spendgate.config import example_config
        from spendgate.engine import SpendGate
        from spendgate.identity import hash_token, new_token
        from spendgate.log import log_path, read_records

        gate_dir = self.root / "gate"
        gate_dir.mkdir()
        config = gate_dir / "spendgate.json"
        buyer_token = new_token()
        data = example_config()
        data["identity_hashes"] = {"buyer": hash_token(buyer_token)}
        config.write_text(json.dumps(data) + "\n", encoding="utf-8")
        gate = SpendGate(config, gate_dir / "state")
        gate.initialize()
        decision = gate.check("buyer", "pay", 100, "USD", "office-supplies", identity_token=buyer_token)
        spend_hash = read_records(log_path(gate_dir / "state"))[-1]["record_hash"]

        action_log = ActionRefusalLog(self.root / "actions.jsonl")
        action_record = action_log.append(
            agent_id="buyer",
            requested_action="pay",
            outcome="done",
            reason="within policy",
            rule_ref="spendgate.within_policy",
            plan=["check", "pay"],
        )

        drill = run_drill(self.root / "drill", target_name="sample")
        drill_hash = json.loads(drill.receipt_path.read_text(encoding="utf-8"))["receipt_hash"]

        case, _ = open_case(self.root / "case")
        case.add_evidence(source="spendgate", evidence_hash=spend_hash, file_path=log_path(gate_dir / "state"))
        case.add_evidence(
            source="action-refusal-log",
            evidence_hash=action_record["record_hash"],
            file_path=self.root / "actions.jsonl",
        )
        case.add_evidence(source="ksdrill", evidence_hash=drill_hash, file_path=drill.receipt_path)
        exported = case.export_case()
        self.assertEqual(len(exported["evidence"]), 3)
        self.assertEqual(exported["agent_plan"], ["check", "pay"])
        self.assertEqual(decision.record_hash, spend_hash)
        self.assertEqual(verify_case_dir(case.case_dir), [])

    def test_cli_prints_disclaimer_and_refuses_empty_finding(self) -> None:
        case_dir = str(self.root / "cli-case")
        opened = io.StringIO()
        with redirect_stdout(opened):
            self.assertEqual(
                main(
                    [
                        "open",
                        "--case-dir",
                        case_dir,
                        "--complainant-role",
                        "client",
                        "--respondent-role",
                        "operator",
                        "--dispute",
                        "wrong vendor",
                    ]
                ),
                EXIT_OK,
            )
        finding = io.StringIO()
        with redirect_stdout(finding):
            self.assertEqual(main(["finding", "--case-dir", case_dir]), EXIT_FAIL)
        verified = io.StringIO()
        with redirect_stdout(verified):
            self.assertEqual(main(["verify", "--case-dir", case_dir]), EXIT_OK)
        for text in (opened.getvalue(), finding.getvalue(), verified.getvalue()):
            self.assertIn("Not legal advice", text)
            self.assertIn("Not arbitration", text)
            self.assertIn("makes no rulings", text)
        self.assertIn("Not legal advice", DISCLAIMER)
        self.assertIn("Not arbitration", DISCLAIMER)
        self.assertIn("makes no rulings", DISCLAIMER)

    def test_correction_appends_and_leaves_the_original(self) -> None:
        case, _ = open_case(self.root / "case")
        opened = case.records()[0]
        case.record_correction(record_id=opened["record_id"], note="complainant clarified the vendor name")
        records = case.records()
        self.assertEqual(records[0]["dispute"], "the agent paid the wrong vendor")
        self.assertEqual(records[1]["record_type"], "correction_recorded")
        self.assertEqual(records[1]["corrects_record_id"], opened["record_id"])
        self.assertEqual(verify_case_dir(case.case_dir), [])

    def test_personal_name_requires_party_agreement(self) -> None:
        case = CaseFile(self.root / "named")
        with self.assertRaises(CaseError):
            case.open_case(
                complainant_role="client",
                respondent_role="operator",
                dispute="wrong vendor",
                complainant_name="Alex",
            )

    def test_secret_or_card_is_refused(self) -> None:
        case = CaseFile(self.root / "secret-case")
        with self.assertRaises(CaseError):
            case.open_case(
                complainant_role="client",
                respondent_role="operator",
                dispute="card 4111111111111111 was charged",
            )


if __name__ == "__main__":
    unittest.main()
