"""Define the TableReconciliationsRepo outbound port."""

from __future__ import annotations

from abc import abstractmethod
from typing import TYPE_CHECKING

from base import Repository
from context.table_maintenance.application.domain.model.table_reconciliation import (
    TableReconciliation,
)

if TYPE_CHECKING:
    from datetime import datetime

    from context.table_maintenance.application.domain.model.shared import TableId


class TableReconciliationsRepo(Repository[TableReconciliation]):
    """Persist and query TableReconciliation aggregates."""

    @abstractmethod
    def save(self, reconciliation: TableReconciliation) -> None:
        """Store the reconciliation: insert it, or replace the stored one with its id while no start is recorded on it.

        The stored one is replaced while its plan start is ``pending`` or ``nothing_to_start`` (a
        reconciliation with nothing to start never records a start), so a retried reconcile that
        saved before replaces its own record. Raise ``ConflictError`` when the stored one has its
        start recorded (``started``, ``start_failed`` or ``not_started``); it is then left as it was.
        """

    @abstractmethod
    def latest_for(self, table_uuid: TableId) -> TableReconciliation | None:
        """Return the table's reconciliation reconciled last (the greater id on a tie), or None."""

    @abstractmethod
    def list_by_table(
        self,
        table_uuid: TableId,
        *,
        before: datetime | None = None,
        limit: int = 50,
    ) -> list[TableReconciliation]:
        """Return up to ``limit`` reconciliations of the table, newest first, strictly before ``before``."""

    @abstractmethod
    def delete_expired(self, table_uuid: TableId, cutoff: datetime) -> int:
        """Delete the table's reconciliations before ``cutoff``, except its latest, and return how many went."""
