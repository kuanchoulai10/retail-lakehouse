"""Tests for DiscoveryApplied: what one discovery of a known table changed, how to save it and what to send."""

from __future__ import annotations

import pytest

from context.table_maintenance.application.domain.model.table import (
    DiscoveryApplied,
    TableChange,
    TableManagementChange,
)


def _applied(
    change: TableManagementChange = TableManagementChange.UNCHANGED,
    *,
    renamed: bool = False,
    commit_moved: bool = False,
) -> DiscoveryApplied:
    return DiscoveryApplied(renamed=renamed, change=change, commit_moved=commit_moved)


def test_a_management_change_sends_its_own_notification_whatever_was_seen():
    """A table managed is sent ``managed`` and one unmanaged ``stopped``, never the change the caller saw."""
    managed = _applied(TableManagementChange.MANAGED)
    unmanaged = _applied(TableManagementChange.UNMANAGED)
    assert managed.notification(TableChange.SEEN, managed=True) == TableChange.MANAGED
    assert managed.notification(None, managed=True) == TableChange.MANAGED
    assert unmanaged.notification(TableChange.UPDATED, managed=False) == TableChange.STOPPED
    assert unmanaged.notification(None, managed=False) == TableChange.STOPPED


@pytest.mark.parametrize("change", [TableManagementChange.UNCHANGED, TableManagementChange.DECISION_CHANGED])
def test_discovery_applied_sends_the_seen_change_only_for_a_managed_unchanged_table(change: TableManagementChange):
    """With no management change, only a managed table is sent the change the caller saw, and only when given."""
    applied = _applied(change)
    assert applied.notification(TableChange.SEEN, managed=True) == TableChange.SEEN
    assert applied.notification(TableChange.UPDATED, managed=True) == TableChange.UPDATED
    assert applied.notification(None, managed=True) is None
    assert applied.notification(TableChange.SEEN, managed=False) is None


def test_commit_only_is_not_a_full_save():
    """A discovery whose only change is a newer commit is not a full save; a rename or any decision change is."""
    assert _applied(commit_moved=True).needs_full_save is False
    assert _applied().needs_full_save is False
    assert _applied(renamed=True).needs_full_save is True
    assert _applied(renamed=True, commit_moved=True).needs_full_save is True
    for change in (
        TableManagementChange.MANAGED,
        TableManagementChange.UNMANAGED,
        TableManagementChange.DECISION_CHANGED,
    ):
        assert _applied(change, commit_moved=True).needs_full_save is True
