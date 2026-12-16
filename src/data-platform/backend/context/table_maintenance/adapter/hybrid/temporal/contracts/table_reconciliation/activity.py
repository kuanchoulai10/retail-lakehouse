"""Define the TableReconciliationActivity names."""

from __future__ import annotations

from enum import StrEnum


class TableReconciliationActivity(StrEnum):
    """Name the activities a table reconciliation workflow calls."""

    RECONCILE_TABLE = "reconcile_table"
    RECORD_RECONCILIATION_START = "record_reconciliation_start"
    GET_WORKFLOW_RUNNING = "get_workflow_running"
    CREATE_MAINTENANCE_RUNS = "create_maintenance_runs"
    SKIP_MAINTENANCE_RUNS = "skip_maintenance_runs"
    ISSUE_RECONCILIATION_ID = "issue_reconciliation_id"
    ISSUE_RUN_IDS = "issue_run_ids"
