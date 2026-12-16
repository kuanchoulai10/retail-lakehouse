"""Define the RecordTableReconciliationService."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from context.table_maintenance.application.domain.model.shared import (
    AssessmentReason,
    MaintenanceOperation,
    Measurement,
    MeasurementComparison,
    MeasurementUnit,
    TableId,
    TableMaintenancePolicyId,
    TableMaintenanceRunId,
    TableReconciliationId,
)
from context.table_maintenance.application.domain.model.table_maintenance_policy import TableMaintenancePolicyName
from context.table_maintenance.application.domain.model.table_reconciliation import (
    MaintenanceRunAssessment,
    PlanStart,
    ReconciliationOutcome,
    TableReconciliation,
    WakeReason,
)
from context.table_maintenance.application.exceptions import ValidationError
from context.table_maintenance.application.port.inbound.table_reconciliation import (
    RecordTableReconciliationUseCase,
    RecordTableReconciliationUseCaseInput,
    RecordTableReconciliationUseCaseOutput,
)
from context.table_maintenance.application.service.shared import policy_target_of, translate_domain_errors

if TYPE_CHECKING:
    from context.table_maintenance.application.port.outbound.table_reconciliation import (
        TableReconciliationsRepo,
    )

_RETENTION = timedelta(days=30)


class RecordTableReconciliationService(RecordTableReconciliationUseCase):
    """Record one reconciliation pass with its plan start, and purge this table's records past retention."""

    def __init__(self, reconciliations_repo: TableReconciliationsRepo) -> None:
        """Bind the repo."""
        self._reconciliations_repo = reconciliations_repo

    def execute(self, request: RecordTableReconciliationUseCaseInput) -> RecordTableReconciliationUseCaseOutput:
        """Store the reconciliation unless its id already exists, then purge old records.

        The plan start is recorded from the request: started with the given runs, or start failed.
        A plan with operations needs one of the two.
        """
        with translate_domain_errors():
            reconciliation_id = TableReconciliationId(request.reconciliation_id)
            table_uuid = TableId(request.table_uuid)
            if request.run_ids and request.run_start_failed:
                raise ValidationError("a maintenance plan either started or failed to start, not both")
            if self._reconciliations_repo.get(reconciliation_id) is not None:
                self._purge(table_uuid, request)
                return RecordTableReconciliationUseCaseOutput(recorded=False)
            reconciliation = TableReconciliation.record(
                id=reconciliation_id,
                table_uuid=table_uuid,
                reconciled_at=request.reconciled_at,
                wake_reasons=_wake_reasons(request.wake_reasons),
                dry_run=request.dry_run,
                outcome=_outcome(request.status),
                skip_reason=request.skip_reason,
                assessments=[_assessment(check) for check in request.checks],
                drifted_partitions=(),
                policy_id=TableMaintenancePolicyId(request.policy_id),
                policy_name=TableMaintenancePolicyName(value=request.policy_name),
                policy_version=request.policy_version,
                policy_target=policy_target_of(request.policy_target),
            )
            if request.run_ids:
                reconciliation.record_start(_run_ids(request.run_ids))
            elif request.run_start_failed:
                reconciliation.record_start_failed()
            if reconciliation.plan_start is PlanStart.PENDING:
                raise ValidationError("a maintenance plan with operations needs its runs or a failed start")
            self._reconciliations_repo.save(reconciliation)
            self._purge(table_uuid, request)
        return RecordTableReconciliationUseCaseOutput(recorded=True)

    def _purge(self, table_uuid: TableId, request: RecordTableReconciliationUseCaseInput) -> None:
        self._reconciliations_repo.delete_expired(table_uuid, request.reconciled_at - _RETENTION)


def _wake_reasons(raw: dict[str, int]) -> dict[WakeReason, int]:
    try:
        return {WakeReason(reason): count for reason, count in raw.items()}
    except ValueError as exc:
        raise ValidationError(f"unknown wake reason: {exc}") from exc


def _outcome(status: str) -> ReconciliationOutcome:
    match status:
        case "planned":
            return ReconciliationOutcome.PLANNED
        case "skip":
            return ReconciliationOutcome.SKIPPED
        case _:
            raise ValidationError(f"unknown reconciliation status: {status!r}")


def _run_ids(raw: dict[str, str]) -> dict[MaintenanceOperation, TableMaintenanceRunId]:
    try:
        return {MaintenanceOperation(operation): TableMaintenanceRunId(run_id) for operation, run_id in raw.items()}
    except ValueError as exc:
        raise ValidationError(f"invalid run ids {raw!r}: {exc}") from exc


def _assessment(check: dict[str, Any]) -> MaintenanceRunAssessment:
    try:
        return MaintenanceRunAssessment(
            operation=MaintenanceOperation(check["operation"]),
            reason=AssessmentReason(check["reason"]),
            measurements=tuple(_measurement(m) for m in check.get("measurements", [])),
            next_eligible_at=_instant(check.get("next_eligible_at")),
            last_run_at=_instant(check.get("last_run_at")),
            last_written_at=_instant(check.get("last_written_at")),
            consecutive_failures=check.get("consecutive_failures", 0),
            intervention_reason=check.get("intervention_reason"),
        )
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise ValidationError(f"invalid check {check!r}: {exc}") from exc


def _measurement(raw: dict[str, Any]) -> Measurement:
    comparison = raw.get("comparison")
    return Measurement(
        key=raw["key"],
        observed=raw["observed"],
        unit=MeasurementUnit(raw["unit"]),
        threshold=raw.get("threshold"),
        comparison=MeasurementComparison(comparison) if comparison is not None else None,
    )


def _instant(value: datetime | str | None) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)
