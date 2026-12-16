"""Define the RecordReconciliationStartService."""

from __future__ import annotations

from typing import TYPE_CHECKING

from context.table_maintenance.application.domain.model.shared import (
    MaintenanceOperation,
    TableMaintenanceRunId,
    TableReconciliationId,
)
from context.table_maintenance.application.exceptions import NotFoundError, ValidationError
from context.table_maintenance.application.port.inbound.table_reconciliation import (
    RecordReconciliationStartUseCase,
    RecordReconciliationStartUseCaseInput,
    RecordReconciliationStartUseCaseOutput,
)
from context.table_maintenance.application.service.shared import translate_domain_errors

if TYPE_CHECKING:
    from context.table_maintenance.application.domain.model.table_reconciliation import TableReconciliation
    from context.table_maintenance.application.port.outbound.table_reconciliation import (
        TableReconciliationsRepo,
    )


class RecordReconciliationStartService(RecordReconciliationStartUseCase):
    """Record what became of the start of a reconciliation's maintenance plan."""

    def __init__(self, reconciliations_repo: TableReconciliationsRepo) -> None:
        """Bind the reconciliations repo."""
        self._reconciliations_repo = reconciliations_repo

    def execute(self, request: RecordReconciliationStartUseCaseInput) -> RecordReconciliationStartUseCaseOutput:
        """Record the plan start on the reconciliation and save it when that moved its start.

        A repeat of the start already recorded (the same runs for ``started``) changes and saves
        nothing and answers ``recorded`` false, so a retried request succeeds. An unknown
        reconciliation is NotFoundError, another start after one was recorded (or any start of a plan
        with nothing to start) ConflictError, and runs that are not one per planned operation
        ValidationError, as are runs given with any other start.
        """
        if request.start != "started" and request.run_ids:
            raise ValidationError(f"a plan start of {request.start} names no runs")
        with translate_domain_errors():
            reconciliation_id = TableReconciliationId(request.reconciliation_id)
            reconciliation = self._reconciliations_repo.get(reconciliation_id)
            if reconciliation is None:
                raise NotFoundError(f"table reconciliation {request.reconciliation_id} not found")
            recorded = _record(reconciliation, request)
            if recorded:
                self._reconciliations_repo.save(reconciliation)
        return RecordReconciliationStartUseCaseOutput(recorded=recorded)


def _record(reconciliation: TableReconciliation, request: RecordReconciliationStartUseCaseInput) -> bool:
    match request.start:
        case "started":
            runs = {MaintenanceOperation(op): TableMaintenanceRunId(run) for op, run in request.run_ids.items()}
            return reconciliation.record_start(runs)
        case "start_failed":
            return reconciliation.record_start_failed()
        case "not_started":
            return reconciliation.record_not_started()
