"""Define the ReconcileTableUseCaseInput."""

from __future__ import annotations

from datetime import datetime

from base import UseCaseInput


class ReconcileTableUseCaseInput(UseCaseInput):
    """Carry the request to reconcile a table once.

    ``reconciliation_id`` is the ``rc-`` id the reconciliation is saved under; a retry sends the same
    one, which replaces the reconciliation saved before while its plan start is pending.
    ``wake_reasons`` counts each reason the reconciliation was woken for. ``manual_operations`` are
    the operations a manual run requests (``None`` for a scheduled pass), and ``manual_priority``
    the priority a manual run sets for its runs; without it the plan carries the table's own.
    """

    reconciliation_id: str
    table_uuid: str
    now: datetime
    wake_reasons: dict[str, int]
    manual_operations: tuple[str, ...] | None = None
    manual_priority: str | None = None
