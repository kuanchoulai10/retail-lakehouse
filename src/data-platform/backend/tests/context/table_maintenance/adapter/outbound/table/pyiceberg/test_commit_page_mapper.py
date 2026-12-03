"""Test what the commit page mapper reads from each snapshot: its commit time and its summary's counters."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from pyiceberg.table.snapshots import Operation, Summary

from context.table_maintenance.adapter.outbound.table.pyiceberg import commit_page_from_table
from context.table_maintenance.application.port.outbound.table import TableCommitSelection

if TYPE_CHECKING:
    from pyiceberg.table import Table

COUNTERS = {
    "added_records": "added-records",
    "deleted_records": "deleted-records",
    "added_data_files": "added-data-files",
    "deleted_data_files": "deleted-data-files",
    "added_delete_files": "added-delete-files",
    "removed_delete_files": "removed-delete-files",
}


def _commit(summary: dict[str, str]) -> dict[str, Any]:
    snapshot = SimpleNamespace(
        snapshot_id=7,
        parent_snapshot_id=6,
        timestamp_ms=1_761_307_200_000,
        sequence_number=1,
        schema_id=0,
        summary=Summary(Operation.APPEND, **summary),
    )
    table = SimpleNamespace(metadata=SimpleNamespace(table_uuid="u-1", snapshots=[snapshot]))
    (commit,) = commit_page_from_table(cast("Table", table), TableCommitSelection(limit=1)).commits
    return commit


def test_the_commit_time_is_an_aware_utc_datetime() -> None:
    """``committed_at`` is the snapshot's timestamp as a ``datetime`` in UTC, not text."""
    committed_at = _commit({})["committed_at"]
    assert isinstance(committed_at, datetime)
    assert committed_at.tzinfo is UTC
    assert committed_at == datetime(2025, 10, 24, 12, 0, tzinfo=UTC)


def test_numeric_value_is_parsed() -> None:
    """A numeric string value is parsed to an int."""
    assert _commit({"added-records": "12"})["added_records"] == 12


def test_missing_key_is_none() -> None:
    """A missing key gives None."""
    assert _commit({})["added_records"] is None


def test_non_numeric_value_is_none() -> None:
    """A non-numeric value gives None."""
    assert _commit({"added-records": "abc"})["added_records"] is None


@pytest.mark.parametrize(("field", "key"), list(COUNTERS.items()))
def test_commit_counters_are_parsed(field: str, key: str) -> None:
    """Each of the six counters is parsed from its Iceberg summary key; absent or not a number is None."""
    assert _commit({key: "12"})[field] == 12
    assert _commit({key: "abc"})[field] is None
    assert _commit({})[field] is None


def test_the_summary_is_kept_as_it_is() -> None:
    """The commit still carries the snapshot summary, operation included, as text."""
    assert _commit({"added-records": "12"})["summary"] == {"operation": "append", "added-records": "12"}


def test_a_snapshot_without_a_summary_has_no_counters() -> None:
    """A snapshot that has no summary reads every counter as None."""
    snapshot = SimpleNamespace(
        snapshot_id=7, parent_snapshot_id=None, timestamp_ms=0, sequence_number=1, schema_id=None, summary=None
    )
    table = SimpleNamespace(metadata=SimpleNamespace(table_uuid="u-1", snapshots=[snapshot]))
    (commit,) = commit_page_from_table(cast("Table", table), TableCommitSelection(limit=1)).commits
    assert all(commit[field] is None for field in COUNTERS)
