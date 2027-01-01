from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from dispute_case_file.casefile import CaseFile


class FrozenClock:
    def __init__(self, moment: datetime | None = None) -> None:
        self.moment = moment or datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, **kwargs: int) -> None:
        self.moment = self.moment + timedelta(**kwargs)


FINDING = {
    "what_happened": "agent paid a new vendor",
    "agent_and_version": "buyer 0.1",
    "control_failed": "new payee hold",
    "who_approved_what": "owner approved hold_1",
    "money_or_data_affected": "500 USD",
    "fix": "refund requested by operator",
    "who_pays": "operator",
    "retest_date": "2027-01-07",
    "reviewer_role": "reviewer",
    "finding_date": "2026-12-31",
}


def open_case(path: Path, clock: FrozenClock | None = None, urgent: bool = False) -> tuple[CaseFile, FrozenClock]:
    clock = clock or FrozenClock()
    case = CaseFile(path, clock=clock)
    case.open_case(
        complainant_role="client",
        respondent_role="operator",
        dispute="the agent paid the wrong vendor",
        urgent=urgent,
    )
    return case, clock
