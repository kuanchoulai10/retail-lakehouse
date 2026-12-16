"""Define the ReconcileTableUseCaseOutput."""

from __future__ import annotations

from typing import Any

from base import UseCaseOutput


class ReconcileTableUseCaseOutput(UseCaseOutput):
    """Carry the maintenance plan one reconciliation of a table decided.

    ``recorded`` tells whether the reconciliation was saved: it is not for a table maintenance does
    not know (``table_found`` false). ``operations`` is the maintenance plan, empty for a skip, a
    dry run or nothing due; ``status`` is ``planned`` or ``skip`` with its ``reason``.

    ``table_name`` is the fully qualified ``catalog.namespace.table`` name, or
    ``None`` when the table is unknown. ``policy_id`` (the
    policy's ``mp-`` id, not its name, which may change), ``policy_version`` and
    ``policy_target`` point at the maintenance policy that
    was applied and where it is attached (``None`` for the default with nothing
    attached); they are ``None`` only when the table is unknown. ``policy_name`` is
    that policy's name when the table was reconciled, carried to the runs the plan starts
    for display only (``None`` likewise). ``priority`` is
    the priority the run the plan starts gets: the manual priority when one was
    given, else the table's own (P3 when the table is unknown).
    ``schedule_interval_seconds`` is how long the reconciliation waits between checks of the table
    (the policy's ``on.schedule``), and ``catalog_commit_debounce_seconds`` how long the window a
    catalog commit opens stays open before the check it calls for (``None``: the policy has no
    ``on.catalog_commit``, so commits call for no check); an unknown table answers the platform
    default's.
    """

    class Operation(UseCaseOutput):
        """One planned operation with what its job does and the size it starts at.

        ``content`` is the job content in primitives: the operation's settings and, for a compaction,
        the partitions it rewrites per spec (empty means the whole table).
        """

        operation: str
        content: dict[str, Any]
        start_size: str = "S"

    recorded: bool
    status: str
    reason: str | None
    schedule_interval_seconds: int
    catalog_commit_debounce_seconds: int | None
    table_name: str | None
    operations: tuple[Operation, ...]
    dry_run: bool = False
    table_found: bool = True
    policy_id: str | None = None
    policy_name: str | None = None
    policy_version: int | None = None
    policy_target: dict[str, Any] | None = None
    priority: str = "P3"
