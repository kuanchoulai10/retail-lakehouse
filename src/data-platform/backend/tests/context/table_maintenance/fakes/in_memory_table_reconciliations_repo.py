"""Define the InMemoryTableReconciliationsRepo fake."""

from __future__ import annotations

from typing import TYPE_CHECKING

from context.table_maintenance.application.exceptions import ConflictError
from context.table_maintenance.application.port.outbound.table_reconciliation import (
    PlanStart,
    TableReconciliationsRepo,
)

if TYPE_CHECKING:
    from datetime import datetime

    from base import EntityId
    from context.table_maintenance.application.domain.model.shared import TableId
    from context.table_maintenance.application.domain.model.table_reconciliation import (
        TableReconciliation,
    )


class InMemoryTableReconciliationsRepo(TableReconciliationsRepo):
    """Keep reconciliations in a dict, each as a copy so a caller's later changes are not stored."""

    def __init__(self) -> None:
        """Start empty."""
        self.items: dict[str, TableReconciliation] = {}

    def create(self, entity: TableReconciliation) -> TableReconciliation:
        """Insert a reconciliation."""
        if entity.id.value in self.items:
            raise ConflictError(f"reconciliation {entity.id.value} already exists")
        self.items[entity.id.value] = entity.model_copy(deep=True)
        return entity

    def save(self, reconciliation: TableReconciliation) -> None:
        """Insert the reconciliation, or replace the stored one with its id while no start is recorded on it."""
        stored = self.items.get(reconciliation.id.value)
        if stored is not None and stored.plan_start not in {PlanStart.PENDING, PlanStart.NOTHING_TO_START}:
            msg = f"reconciliation {reconciliation.id.value} already recorded its plan start as {stored.plan_start}"
            raise ConflictError(msg)
        self.items[reconciliation.id.value] = reconciliation.model_copy(deep=True)

    def get(self, entity_id: EntityId) -> TableReconciliation | None:
        """Return a copy of the reconciliation or None."""
        found = self.items.get(entity_id.value)
        return None if found is None else found.model_copy(deep=True)

    def list_all(self) -> list[TableReconciliation]:
        """Return all reconciliations."""
        return [r.model_copy(deep=True) for r in self.items.values()]

    def latest_for(self, table_uuid: TableId) -> TableReconciliation | None:
        """Return the table's reconciliation reconciled last (the greater id on a tie), or None."""
        found = self.list_by_table(table_uuid, limit=1)
        return found[0] if found else None

    def list_by_table(
        self,
        table_uuid: TableId,
        *,
        before: datetime | None = None,
        limit: int = 50,
    ) -> list[TableReconciliation]:
        """Return up to ``limit`` reconciliations of the table, newest first, strictly before ``before``."""
        found = [
            r
            for r in self.items.values()
            if r.table_uuid == table_uuid and (before is None or r.reconciled_at < before)
        ]
        found.sort(key=lambda r: (r.reconciled_at, r.id.value), reverse=True)
        return [r.model_copy(deep=True) for r in found[:limit]]

    def delete_expired(self, table_uuid: TableId, cutoff: datetime) -> int:
        """Delete the table's reconciliations before ``cutoff``, except its latest, and return how many went."""
        latest = self.latest_for(table_uuid)
        doomed = [
            key
            for key, r in self.items.items()
            if r.table_uuid == table_uuid and r.reconciled_at < cutoff and (latest is None or r.id != latest.id)
        ]
        for key in doomed:
            del self.items[key]
        return len(doomed)
