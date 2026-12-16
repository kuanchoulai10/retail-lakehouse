"""Define the TableReconciliationRowMapper."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from context.table_maintenance.adapter.outbound.shared.sql import IsoDatetimeCodec
from context.table_maintenance.application.port.outbound.table_reconciliation import (
    AssessmentReason,
    DriftedPartition,
    MaintenanceOperation,
    MaintenanceRunAssessment,
    Measurement,
    MeasurementComparison,
    MeasurementUnit,
    PlanStart,
    PolicyTarget,
    ReconciliationOutcome,
    TableId,
    TableMaintenancePolicyId,
    TableMaintenancePolicyName,
    TableMaintenanceRunId,
    TableReconciliation,
    TableReconciliationId,
    WakeReason,
)

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy import RowMapping


def _encode_measurement(m: Measurement) -> dict[str, Any]:
    return {
        "key": m.key,
        "observed": m.observed,
        "unit": m.unit.value,
        "threshold": m.threshold,
        "comparison": None if m.comparison is None else m.comparison.value,
    }


def _decode_measurement(data: dict[str, Any]) -> Measurement:
    comparison = data["comparison"]
    return Measurement(
        key=data["key"],
        observed=data["observed"],
        unit=MeasurementUnit(data["unit"]),
        threshold=data["threshold"],
        comparison=None if comparison is None else MeasurementComparison(comparison),
    )


def _encode_assessment(a: MaintenanceRunAssessment) -> dict[str, Any]:
    return {
        "operation": a.operation.value,
        "reason": a.reason.value,
        "measurements": [_encode_measurement(m) for m in a.measurements],
        "next_eligible_at": IsoDatetimeCodec.encode(a.next_eligible_at),
        "last_run_at": IsoDatetimeCodec.encode(a.last_run_at),
        "last_written_at": IsoDatetimeCodec.encode(a.last_written_at),
        "consecutive_failures": a.consecutive_failures,
        "intervention_reason": a.intervention_reason,
    }


def _decode_assessment(data: dict[str, Any]) -> MaintenanceRunAssessment:
    return MaintenanceRunAssessment(
        operation=MaintenanceOperation(data["operation"]),
        reason=AssessmentReason(data["reason"]),
        measurements=tuple(_decode_measurement(m) for m in data["measurements"]),
        next_eligible_at=IsoDatetimeCodec.decode(data["next_eligible_at"]),
        last_run_at=IsoDatetimeCodec.decode(data["last_run_at"]),
        last_written_at=IsoDatetimeCodec.decode(data["last_written_at"]),
        consecutive_failures=data["consecutive_failures"],
        intervention_reason=data["intervention_reason"],
    )


def _encode_drifted_partition(p: DriftedPartition) -> dict[str, Any]:
    return {"spec_id": p.spec_id, "values": list(p.values), "since": IsoDatetimeCodec.encode(p.since)}


def _decode_drifted_partition(data: dict[str, Any]) -> DriftedPartition:
    return DriftedPartition(spec_id=data["spec_id"], values=tuple(data["values"]), since=_since(data["since"]))


def _since(value: str | None) -> datetime:
    since = IsoDatetimeCodec.decode(value)
    if since is None:
        msg = "a drifted partition needs the time it drifted"
        raise ValueError(msg)
    return since


class TableReconciliationRowMapper:
    """Convert between TableReconciliation aggregates and table rows."""

    @staticmethod
    def to_values(rec: TableReconciliation) -> dict[str, Any]:
        """Return the column values of the aggregate."""
        return {
            "id": rec.id.value,
            "table_uuid": rec.table_uuid.value,
            "reconciled_at": rec.reconciled_at,
            "wake_reasons_json": {reason.value: count for reason, count in rec.wake_reasons.items()},
            "dry_run": rec.dry_run,
            "outcome": rec.outcome.value,
            "skip_reason": rec.skip_reason,
            "assessments_json": [_encode_assessment(a) for a in rec.assessments],
            "drifted_partitions_json": [_encode_drifted_partition(p) for p in rec.drifted_partitions],
            "plan_start": rec.plan_start.value,
            "run_ids_json": {operation.value: run_id.value for operation, run_id in rec.run_ids.items()},
            "policy_id": rec.policy_id.value,
            "policy_name": rec.policy_name.value,
            "policy_version": rec.policy_version,
            "policy_target_json": None if rec.policy_target is None else rec.policy_target.to_primitives(),
        }

    @staticmethod
    def to_aggregate(row: RowMapping) -> TableReconciliation:
        """Rebuild the aggregate from a row."""
        target = row["policy_target_json"]
        return TableReconciliation(
            id=TableReconciliationId(row["id"]),
            table_uuid=TableId(row["table_uuid"]),
            reconciled_at=row["reconciled_at"],
            wake_reasons={WakeReason(reason): count for reason, count in row["wake_reasons_json"].items()},
            dry_run=row["dry_run"],
            outcome=ReconciliationOutcome(row["outcome"]),
            skip_reason=row["skip_reason"],
            assessments=tuple(_decode_assessment(d) for d in row["assessments_json"]),
            drifted_partitions=tuple(_decode_drifted_partition(d) for d in row["drifted_partitions_json"]),
            plan_start=PlanStart(row["plan_start"]),
            run_ids={
                MaintenanceOperation(operation): TableMaintenanceRunId(run_id)
                for operation, run_id in row["run_ids_json"].items()
            },
            policy_id=TableMaintenancePolicyId(row["policy_id"]),
            policy_name=TableMaintenancePolicyName(value=row["policy_name"]),
            policy_version=row["policy_version"],
            policy_target=None if target is None else PolicyTarget.from_primitives(target),
        )
