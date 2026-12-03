"""Test apply_discovery: one discovery of a known table renames it, decides it and records its last commit."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from context.table_maintenance.application.domain.model.shared import TableId
from context.table_maintenance.application.domain.model.table import (
    DiscoveryApplied,
    Table,
    TableManagementChange,
    TableName,
    TableStatus,
)
from context.table_maintenance.application.domain.service.table import apply_discovery
from tests.context.table_maintenance.discovery_decision_samples import MANAGED, UNMANAGED

T0 = datetime(2026, 1, 1, tzinfo=UTC)
T1 = T0 + timedelta(hours=1)
NAME = TableName(catalog="iceberg", namespace="sales", table="orders")
RENAMED = TableName(catalog="iceberg", namespace="sales", table="orders_v2")


def _managed() -> Table:
    return Table.register(TableId("u"), NAME, MANAGED, T0)


def test_apply_discovery_renames_decides_and_records_the_commit():
    """A table found under a new name is renamed, decided by the decision and moved to its newer commit."""
    table = _managed()

    applied = apply_discovery(table, RENAMED, UNMANAGED, T1, last_committed_at=T1)

    assert applied == DiscoveryApplied(renamed=True, change=TableManagementChange.UNMANAGED, commit_moved=True)
    assert (table.name, table.status, table.decided_by) == (RENAMED, TableStatus.UNMANAGED, UNMANAGED.decided_by)
    assert table.last_committed_at == T1


def test_apply_discovery_under_the_same_name_does_not_rename():
    """A table found under its own name, decided the same, with no newer commit, changes nothing."""
    table = _managed()
    table.record_last_commit(T1)

    applied = apply_discovery(table, NAME, MANAGED, T1, last_committed_at=T0)

    assert applied == DiscoveryApplied(renamed=False, change=TableManagementChange.UNCHANGED, commit_moved=False)
    assert (table.name, table.updated_at, table.last_committed_at) == (NAME, T0, T1)


def test_apply_discovery_with_no_commit_moves_nothing():
    """A table the catalog reports no commit for keeps its last commit, and the commit did not move."""
    table = _managed()

    applied = apply_discovery(table, NAME, MANAGED, T1, last_committed_at=None)

    assert applied.commit_moved is False
    assert table.last_committed_at is None


def test_apply_discovery_of_only_a_newer_commit_is_not_a_full_save():
    """A table whose only change is a newer commit has the commit moved and needs no full save."""
    table = _managed()

    applied = apply_discovery(table, NAME, MANAGED, T1, last_committed_at=T1)

    assert applied == DiscoveryApplied(renamed=False, change=TableManagementChange.UNCHANGED, commit_moved=True)
    assert applied.needs_full_save is False
