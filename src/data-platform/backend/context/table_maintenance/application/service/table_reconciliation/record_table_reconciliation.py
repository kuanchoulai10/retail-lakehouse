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
    OperationOutcome,
    OperationResult,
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

_DUE_REASONS = frozenset(reason.value for reason in AssessmentReason if reason.is_due)

_RESULT_BY_REASON = {
    AssessmentReason.AT_DESIRED_STATE: OperationResult.NOT_NEEDED,
    AssessmentReason.IN_RUN_COOLDOWN: OperationResult.COOLING_DOWN,
    AssessmentReason.IN_FAILURE_BACKOFF: OperationResult.COOLING_DOWN,
    AssessmentReason.NOT_IN_POLICY: OperationResult.OFF,
    AssessmentReason.NOT_REQUESTED: OperationResult.NOT_CHECKED,
    AssessmentReason.NEEDS_MANUAL_INTERVENTION: OperationResult.NEEDS_ATTENTION,
    AssessmentReason.WAITING_FOR_WRITES: OperationResult.WAITING_FOR_WRITES,
}


class RecordTableReconciliationService(RecordTableReconciliationUseCase):
    """Record one reconciliation pass and purge this table's records past retention."""

    def __init__(self, reconciliations_repo: TableReconciliationsRepo) -> None:
        """Bind the repo."""
        self._reconciliations_repo = reconciliations_repo

    def execute(self, request: RecordTableReconciliationUseCaseInput) -> RecordTableReconciliationUseCaseOutput:
        """Store the reconciliation unless its id already exists, then purge old records."""
        with translate_domain_errors():
            reconciliation_id = TableReconciliationId(request.reconciliation_id)
            _refuse_runs_of_unplanned_operations(request)
            table_uuid = TableId(request.table_uuid)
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
                operations=[_operation_outcome(check, request) for check in request.checks],
                policy_id=TableMaintenancePolicyId(request.policy_id),
                policy_name=TableMaintenancePolicyName(value=request.policy_name),
                policy_version=request.policy_version,
                policy_target=policy_target_of(request.policy_target),
            )
            self._reconciliations_repo.create(reconciliation)
            self._purge(table_uuid, request)
        return RecordTableReconciliationUseCaseOutput(recorded=True)

    def _purge(self, table_uuid: TableId, request: RecordTableReconciliationUseCaseInput) -> None:
        self._reconciliations_repo.delete_older_than(table_uuid, request.reconciled_at - _RETENTION)


def _refuse_runs_of_unplanned_operations(request: RecordTableReconciliationUseCaseInput) -> None:
    planned = {check.get("operation") for check in request.checks if check.get("reason") in _DUE_REASONS}
    for operation in request.run_ids:
        if operation not in planned:
            raise ValidationError(f"run for {operation!r}, which is not a planned operation")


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


def _result(
    reason: AssessmentReason, operation: MaintenanceOperation, request: RecordTableReconciliationUseCaseInput
) -> OperationResult:
    if not reason.is_due:
        return _RESULT_BY_REASON[reason]
    if operation.value in request.run_ids:
        return OperationResult.STARTED
    if request.run_start_failed:
        return OperationResult.START_FAILED
    if request.dry_run:
        return OperationResult.WOULD_START
    raise ValidationError("a due operation needs a run, a failed start or a dry run")


def _operation_outcome(check: dict[str, Any], request: RecordTableReconciliationUseCaseInput) -> OperationOutcome:
    try:
        reason = AssessmentReason(check["reason"])
        operation = MaintenanceOperation(check["operation"])
        measurements = tuple(_measurement(m) for m in check.get("measurements", []))
        next_eligible_at = _instant(check.get("next_eligible_at"))
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise ValidationError(f"invalid check {check!r}: {exc}") from exc
    result = _result(reason, operation, request)
    return OperationOutcome(
        operation=operation,
        result=result,
        run_id=TableMaintenanceRunId(request.run_ids[operation.value]) if result is OperationResult.STARTED else None,
        measurements=measurements,
        next_eligible_at=next_eligible_at,
    )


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
