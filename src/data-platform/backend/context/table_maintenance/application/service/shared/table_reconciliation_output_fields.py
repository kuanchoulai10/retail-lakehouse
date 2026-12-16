"""Define the table_reconciliation_output_fields function."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from context.table_maintenance.application.domain.model.table_reconciliation import PlanStart

if TYPE_CHECKING:
    from context.table_maintenance.application.domain.model.shared import DriftedPartition, Measurement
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
        "assessments": tuple(_assessment(a, reconciliation) for a in reconciliation.assessments),
        "drifted_partitions": tuple(_drifted_partition(p) for p in reconciliation.drifted_partitions),
        "plan_start": reconciliation.plan_start.value,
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


def _assessment(assessment: MaintenanceRunAssessment, reconciliation: TableReconciliation) -> dict[str, Any]:
    """Return one assessment's fields; its run is named only once the plan started."""
    started = reconciliation.plan_start is PlanStart.STARTED
    run_id = reconciliation.run_ids.get(assessment.operation) if started else None
    return {
        "operation": assessment.operation.value,
        "reason": assessment.reason.value,
        "due": assessment.is_due,
        "measurements": tuple(_measurement(m) for m in assessment.measurements),
        "next_eligible_at": assessment.next_eligible_at,
        "last_run_at": assessment.last_run_at,
        "consecutive_failures": assessment.consecutive_failures,
        "intervention_reason": assessment.intervention_reason,
        "last_written_at": assessment.last_written_at,
        "run_id": run_id.value if run_id else None,
    }


def _drifted_partition(partition: DriftedPartition) -> dict[str, Any]:
    return {"spec_id": partition.spec_id, "values": tuple(partition.values), "since": partition.since}


def _measurement(measurement: Measurement) -> dict[str, Any]:
    return {
        "key": measurement.key,
        "observed": measurement.observed,
        "unit": measurement.unit.value,
        "threshold": measurement.threshold,
        "comparison": measurement.comparison.value if measurement.comparison else None,
        "met": measurement.met,
    }
