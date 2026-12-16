"""Define the RecordReconciliationStartUseCase port."""

from __future__ import annotations

from abc import abstractmethod

from base import UseCase
from context.table_maintenance.application.port.inbound.table_reconciliation.record_reconciliation_start.input import (  # noqa: E501
    RecordReconciliationStartUseCaseInput,
)
from context.table_maintenance.application.port.inbound.table_reconciliation.record_reconciliation_start.output import (  # noqa: E501
    RecordReconciliationStartUseCaseOutput,
)


class RecordReconciliationStartUseCase(
    UseCase[RecordReconciliationStartUseCaseInput, RecordReconciliationStartUseCaseOutput]
):
    """Record what became of the start of a reconciliation's maintenance plan."""

    @abstractmethod
    def execute(self, request: RecordReconciliationStartUseCaseInput) -> RecordReconciliationStartUseCaseOutput:
        """Record the plan start."""
