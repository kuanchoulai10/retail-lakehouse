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


@pytest.mark.parametrize("change", [TableManagementChange.MANAGED, TableManagementChange.UNMANAGED])
def test_a_management_change_never_sends_the_seen_change(change: TableManagementChange):
    """A table whose management changed is sent its own notification, so the seen change is not sent."""
    applied = _applied(change)
    assert applied.sends_seen_change(TableChange.SEEN, managed=True) is False
    assert applied.sends_seen_change(TableChange.UPDATED, managed=False) is False


@pytest.mark.parametrize("change", [TableManagementChange.UNCHANGED, TableManagementChange.DECISION_CHANGED])
def test_an_unmanaged_table_never_sends_the_seen_change(change: TableManagementChange):
    """With no management change, a table that is not managed is sent nothing."""
    assert _applied(change).sends_seen_change(TableChange.SEEN, managed=False) is False


@pytest.mark.parametrize("change", [TableManagementChange.UNCHANGED, TableManagementChange.DECISION_CHANGED])
def test_no_seen_change_is_never_sent(change: TableManagementChange):
    """With no management change, a managed table is sent nothing when no seen change is given."""
    assert _applied(change).sends_seen_change(None, managed=True) is False


@pytest.mark.parametrize("change", [TableManagementChange.UNCHANGED, TableManagementChange.DECISION_CHANGED])
@pytest.mark.parametrize("seen_change", [TableChange.SEEN, TableChange.UPDATED])
def test_a_managed_unchanged_table_sends_the_seen_change(change: TableManagementChange, seen_change: TableChange):
    """With no management change, a managed table given a seen change is sent it."""
    assert _applied(change).sends_seen_change(seen_change, managed=True) is True
