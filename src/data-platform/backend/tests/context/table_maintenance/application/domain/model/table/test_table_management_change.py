"""Tests for the TableManagementChange enum."""

from __future__ import annotations

from context.table_maintenance.application.domain.model.table import TableChange, TableManagementChange


def test_notification_of_each_change():
    """A table managed is sent ``managed``, one unmanaged ``stopped``; any other change sends nothing of its own."""
    assert {change: change.notification() for change in TableManagementChange} == {
        TableManagementChange.UNCHANGED: None,
        TableManagementChange.MANAGED: TableChange.MANAGED,
        TableManagementChange.UNMANAGED: TableChange.STOPPED,
        TableManagementChange.DECISION_CHANGED: None,
    }
