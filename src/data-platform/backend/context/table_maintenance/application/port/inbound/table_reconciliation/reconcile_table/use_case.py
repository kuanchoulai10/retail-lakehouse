"""Define the ReconcileTableUseCase port."""

from __future__ import annotations

from abc import abstractmethod

from base import UseCase
from context.table_maintenance.application.port.inbound.table_reconciliation.reconcile_table.input import (
    ReconcileTableUseCaseInput,
)
from context.table_maintenance.application.port.inbound.table_reconciliation.reconcile_table.output import (
    ReconcileTableUseCaseOutput,
)


class ReconcileTableUseCase(UseCase[ReconcileTableUseCaseInput, ReconcileTableUseCaseOutput]):
    """Reconcile a table once: decide its maintenance plan and save the reconciliation."""

    @abstractmethod
    def execute(self, request: ReconcileTableUseCaseInput) -> ReconcileTableUseCaseOutput:
        """Reconcile the table and save the reconciliation."""
