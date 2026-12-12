"""Decides which Applied Positions are worth embedding for later reference -
ones that got far enough to carry real signal (reached a stage past the
initial application), active or completed.

This project keeps no stage-history list for an application - only a
`status` field and, for some records, a single `rejected_from_stage` string
set only when a record moves to "Rejected" (see src/board_view.py and
src/mail_view.py). There is no equivalent field for "Withdrawn" or "Offer"
transitions. So for a completed application, `rejected_from_stage` is the
only evidence of a prior stage this app has - when it's missing, the
furthest stage actually reached cannot be determined, and classify() reports
that as ambiguous rather than guessing (even for Offer, where an Interview
almost always happened in practice but nothing in the data proves it).
"""
from src import storage

ELIGIBLE_STAGES = storage.PIPELINE_STATUSES[1:]  # First Call .. Reference Check

ELIGIBLE = "eligible"
NOT_ELIGIBLE = "not_eligible"
AMBIGUOUS = "ambiguous"


def classify(record: dict) -> dict:
    """Returns {"eligibility": ELIGIBLE|NOT_ELIGIBLE|AMBIGUOUS, "reason": str}."""
    status = record.get("status") or ""

    if status in ELIGIBLE_STAGES:
        return {"eligibility": ELIGIBLE, "reason": f"active, currently at '{status}'"}

    if status == "Applied":
        return {"eligibility": NOT_ELIGIBLE, "reason": "never progressed past 'Applied'"}

    if status in storage.OUTCOME_STATUSES:
        furthest = record.get("rejected_from_stage") or ""
        if furthest in ELIGIBLE_STAGES:
            return {"eligibility": ELIGIBLE, "reason": f"{status}, reached '{furthest}' before that"}
        if furthest == "Applied":
            return {"eligibility": NOT_ELIGIBLE, "reason": f"{status} directly from 'Applied'"}
        return {
            "eligibility": AMBIGUOUS,
            "reason": f"{status}, but no prior stage is recorded for this application",
        }

    return {"eligibility": AMBIGUOUS, "reason": f"unrecognized status {status!r}"}
