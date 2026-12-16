"""Define the MaintenanceState value object."""

from __future__ import annotations

from pydantic import Field

from base import ReadOnlyMapping, ValueObject
from context.table_maintenance.application.domain.model.shared import (
    MaintenanceOperation,
    TablePriority,
)
from context.table_maintenance.application.domain.model.table.operation_state import (
    OperationState,
)
from context.table_maintenance.application.domain.model.table.table_status import (
    TableStatus,
)

_SKIP_REASONS = {
    TableStatus.DROPPED: "dropped",
    TableStatus.UNMANAGED: "unmanaged",
    TableStatus.UNDECIDED: "unmanaged",
}


class MaintenanceState(ValueObject):
    """Hold what a reconciliation reads of a table: whether it is managed, its priority and each operation's state.

    Each operation's state carries its last run, its failed runs in a row and its
    needs-manual-intervention mark.
    """

    status: TableStatus
    priority: TablePriority
    operation_states: ReadOnlyMapping[MaintenanceOperation, OperationState] = Field(default_factory=dict)

    def operation_state(self, op: MaintenanceOperation) -> OperationState:
        """Return the state of one operation, empty if never attempted."""
        return self.operation_states.get(op, OperationState())

    def skip_reason(self) -> str | None:
        """Return why a reconciliation skips the table: ``dropped``, or ``unmanaged`` when not managed or undecided.

        ``None`` for a managed table, which is reconciled.
        """
        return _SKIP_REASONS.get(self.status)
