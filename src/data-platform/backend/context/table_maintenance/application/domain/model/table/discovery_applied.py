"""Define the DiscoveryApplied value object."""

from __future__ import annotations

from typing import TYPE_CHECKING

from base import ValueObject
from context.table_maintenance.application.domain.model.table.table_management_change import (
    TableManagementChange,
)

if TYPE_CHECKING:
    from context.table_maintenance.application.domain.model.table.table_change import TableChange


class DiscoveryApplied(ValueObject):
    """Say what one discovery of a known, live table changed about it.

    ``renamed`` tells whether its name changed, ``change`` what its discovery decision changed
    about its management, and ``commit_moved`` whether its last commit moved to a newer one.
    """

    renamed: bool
    change: TableManagementChange
    commit_moved: bool

    @property
    def needs_full_save(self) -> bool:
        """Return whether the table is saved whole: it was renamed, or its decision changed anything.

        A table whose only change is a newer commit has just that written, so a copy of it read
        before another writer's change never puts the rest of it back.
        """
        return self.renamed or self.change is not TableManagementChange.UNCHANGED

    def notification(self, seen_change: TableChange | None, *, managed: bool) -> TableChange | None:
        """Return what the maintenance runtime is told of the table, or None to send nothing.

        A management change sends its own notification. A table whose management did not change
        (a ``DECISION_CHANGED`` included) is sent ``seen_change`` only when it is ``managed``.
        """
        own = self.change.notification()
        if own is not None:
            return own
        return seen_change if managed else None

    def sends_seen_change(self, seen_change: TableChange | None, *, managed: bool) -> bool:
        """Return whether the runtime is sent ``seen_change`` itself, not a notification of a management change.

        It is sent exactly when :meth:`notification` returns it: the management did not change
        (a ``DECISION_CHANGED`` included), the table is ``managed`` and a ``seen_change`` is given.
        """
        return self.change.notification() is None and managed and seen_change is not None
