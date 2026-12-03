"""Define the TableManagementChange enumeration."""

from __future__ import annotations

from enum import StrEnum

from context.table_maintenance.application.domain.model.table.table_change import TableChange


class TableManagementChange(StrEnum):
    """Enumerate what a management decision changed about a known table.

    ``MANAGED`` and ``UNMANAGED`` mean the table changed management.
    ``DECISION_CHANGED`` means its management stays the same, managed or not, but
    another policy, version or rule decides it now (or no policy any more), so only
    what decided it changed: it is saved and nothing is sent. ``UNCHANGED`` means
    nothing changed.
    """

    UNCHANGED = "unchanged"
    MANAGED = "managed"
    UNMANAGED = "unmanaged"
    DECISION_CHANGED = "decision_changed"

    def notification(self) -> TableChange | None:
        """Return what the maintenance runtime is told of this change, or None when it sends nothing of its own.

        A table managed is sent ``managed``, so its workflow starts and checks it at once; one
        unmanaged is sent ``stopped``. Neither ``UNCHANGED`` nor ``DECISION_CHANGED`` sends anything.
        """
        if self is TableManagementChange.MANAGED:
            return TableChange.MANAGED
        if self is TableManagementChange.UNMANAGED:
            return TableChange.STOPPED
        return None
