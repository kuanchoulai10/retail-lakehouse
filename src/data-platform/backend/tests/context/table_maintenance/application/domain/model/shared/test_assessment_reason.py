"""Test the reasons a maintenance run assessment gives."""

from __future__ import annotations

from context.table_maintenance.application.domain.model.shared import AssessmentReason


def test_the_due_reasons_are_drifted_run_cooldown_elapsed_and_manually_requested() -> None:
    """Only a drift, an elapsed run cooldown and a manual request make a run due."""
    assert {r for r in AssessmentReason if r.is_due} == {
        AssessmentReason.DRIFTED,
        AssessmentReason.RUN_COOLDOWN_ELAPSED,
        AssessmentReason.MANUALLY_REQUESTED,
    }


def test_the_reason_values_are_the_glossary_values() -> None:
    """The reasons are the ten the glossary names."""
    assert {r.value for r in AssessmentReason} == {
        "drifted",
        "run_cooldown_elapsed",
        "manually_requested",
        "at_desired_state",
        "in_run_cooldown",
        "in_failure_backoff",
        "needs_manual_intervention",
        "not_in_policy",
        "not_requested",
        "waiting_for_writes",
    }
