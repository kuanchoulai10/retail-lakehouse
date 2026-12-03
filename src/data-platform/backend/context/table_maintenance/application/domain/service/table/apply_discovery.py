"""Define the apply_discovery domain service."""

from __future__ import annotations

from typing import TYPE_CHECKING

from context.table_maintenance.application.domain.model.table import DiscoveryApplied
from context.table_maintenance.application.domain.service.table.decide_table_management import (
    decide_table_management,
)

if TYPE_CHECKING:
    from datetime import datetime

    from context.table_maintenance.application.domain.model.table import Table, TableName
    from context.table_maintenance.application.domain.model.table_discovery_policy import ManagementDecision


def apply_discovery(
    table: Table,
    name: TableName,
    decision: ManagementDecision,
    now: datetime,
    *,
    last_committed_at: datetime | None,
) -> DiscoveryApplied:
    """Apply one discovery of a known, live table to it and say what changed.

    The table is renamed when ``name``, its current name in the catalog, differs, decided again by
    ``decision``, made with that name, and its last commit moves to ``last_committed_at`` when that
    is newer.
    """
    renamed = table.name != name
    if renamed:
        table.rename(name, now)
    change = decide_table_management(table, decision, now)
    commit_moved = table.record_last_commit(last_committed_at)
    return DiscoveryApplied(renamed=renamed, change=change, commit_moved=commit_moved)
