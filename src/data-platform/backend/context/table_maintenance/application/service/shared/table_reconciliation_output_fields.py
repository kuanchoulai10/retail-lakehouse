"""Define the table_reconciliation_output_fields function."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from context.table_maintenance.application.domain.model.shared import AssessmentReason
from context.table_maintenance.application.domain.model.table_reconciliation import PlanStart

if TYPE_CHECKING:
    from context.table_maintenance.application.domain.model.shared import Measurement
    from context.table_maintenance.application.domain.model.table_reconciliation import (
        MaintenanceRunAssessment,
        TableReconciliation,
    )


def table_reconciliation_output_fields(reconciliation: TableReconciliation, names: dict[str, str]) -> dict[str, Any]:
    """Return the output fields of one reconciliation, nested ones as dicts, for the list and the get output.

    ``names`` maps the ids of the policies that still exist to their current names; a policy missing
    from it has been deleted, and the record keeps the name it took when it was written.
    """
    return {
        "reconciliation_id": reconciliation.id.value,
        "table_uuid": reconciliation.table_uuid.value,
        "reconciled_at": reconciliation.reconciled_at,
        "wake_reasons": {reason.value: count for reason, count in reconciliation.wake_reasons.items()},
        "dry_run": reconciliation.dry_run,
        "outcome": reconciliation.outcome.value,
        "skip_reason": reconciliation.skip_reason,
        "operations": tuple(_operation(a, reconciliation) for a in reconciliation.assessments),
        "policy_id": reconciliation.policy_id.value,
        "policy_name": names.get(reconciliation.policy_id.value, reconciliation.policy_name.value),
        "policy_deleted": reconciliation.policy_id.value not in names,
        "policy_version": reconciliation.policy_version,
        "policy_target": _policy_target(reconciliation),
    }


def _policy_target(reconciliation: TableReconciliation) -> dict[str, Any] | None:
    target = reconciliation.policy_target
    if target is None:
        return None
    return {"type": target.type.value, "path": tuple(target.path)}


def _operation(assessment: MaintenanceRunAssessment, reconciliation: TableReconciliation) -> dict[str, Any]:
    run_id = reconciliation.run_ids.get(assessment.operation)
    return {
        "operation": assessment.operation.value,
        "result": _result(assessment, reconciliation.plan_start),
        "measurements": tuple(_measurement(m) for m in assessment.measurements),
        "next_eligible_at": assessment.next_eligible_at,
        "run_id": run_id.value if run_id else None,
    }


_RESULT_OF_REASON = {
    AssessmentReason.AT_DESIRED_STATE: "not_needed",
    AssessmentReason.IN_RUN_COOLDOWN: "cooling_down",
    AssessmentReason.IN_FAILURE_BACKOFF: "cooling_down",
    AssessmentReason.NOT_IN_POLICY: "off",
    AssessmentReason.NOT_REQUESTED: "not_checked",
    AssessmentReason.NEEDS_MANUAL_INTERVENTION: "needs_attention",
    AssessmentReason.WAITING_FOR_WRITES: "waiting_for_writes",
}

_RESULT_OF_PLAN_START = {
    PlanStart.STARTED: "started",
    PlanStart.START_FAILED: "start_failed",
    PlanStart.NOT_STARTED: "start_failed",
    PlanStart.PENDING: "would_start",
    PlanStart.NOTHING_TO_START: "would_start",
}


def _result(assessment: MaintenanceRunAssessment, plan_start: PlanStart) -> str:
    """Return the result the API still shows for an assessment, until it shows the reason and plan start."""
    if not assessment.is_due:
        return _RESULT_OF_REASON[assessment.reason]
    return _RESULT_OF_PLAN_START[plan_start]


def _measurement(measurement: Measurement) -> dict[str, Any]:
    return {
        "key": measurement.key,
        "observed": measurement.observed,
        "unit": measurement.unit.value,
        "threshold": measurement.threshold,
        "comparison": measurement.comparison.value if measurement.comparison else None,
        "met": measurement.met,
    }
