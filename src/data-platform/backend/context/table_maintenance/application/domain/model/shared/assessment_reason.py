"""Define the AssessmentReason enumeration."""

from __future__ import annotations

from enum import StrEnum


class AssessmentReason(StrEnum):
    """Enumerate why a maintenance run assessment finds a run of one operation due or not.

    Due: ``drifted`` (the table is off the operation's desired state), ``run_cooldown_elapsed`` (an
    operation with nothing to measure, whose cooldown has passed) and ``manually_requested``. Not
    due: ``at_desired_state``, ``in_run_cooldown`` (the cooldown after the last run has not
    passed), ``in_failure_backoff`` (the backoff after failed runs has not passed),
    ``needs_manual_intervention``, ``not_in_policy``, ``not_requested`` (a manual run asked for
    other operations) and ``waiting_for_writes`` (a partition to compact is still being written).
    """

    DRIFTED = "drifted"
    RUN_COOLDOWN_ELAPSED = "run_cooldown_elapsed"
    MANUALLY_REQUESTED = "manually_requested"
    AT_DESIRED_STATE = "at_desired_state"
    IN_RUN_COOLDOWN = "in_run_cooldown"
    IN_FAILURE_BACKOFF = "in_failure_backoff"
    NEEDS_MANUAL_INTERVENTION = "needs_manual_intervention"
    NOT_IN_POLICY = "not_in_policy"
    NOT_REQUESTED = "not_requested"
    WAITING_FOR_WRITES = "waiting_for_writes"

    @property
    def is_due(self) -> bool:
        """Tell whether this reason makes a run due."""
        return self in (
            AssessmentReason.DRIFTED,
            AssessmentReason.RUN_COOLDOWN_ELAPSED,
            AssessmentReason.MANUALLY_REQUESTED,
        )
