"""Define the table_reconciliations SQLAlchemy table."""

from __future__ import annotations

from sqlalchemy import JSON, Boolean, Column, Index, Integer, String, Table

from context.table_maintenance.adapter.outbound.shared.sql import UtcDateTime, metadata

table_reconciliations_table = Table(
    "table_reconciliations",
    metadata,
    Column("id", String, primary_key=True),
    Column("table_uuid", String, nullable=False),
    Column("reconciled_at", UtcDateTime, nullable=False),
    Column("wake_reasons_json", JSON, nullable=False),
    Column("dry_run", Boolean, nullable=False),
    Column("outcome", String, nullable=False),
    Column("skip_reason", String, nullable=True),
    Column("assessments_json", JSON, nullable=False),
    Column("drifted_partitions_json", JSON, nullable=False),
    Column("plan_start", String, nullable=False),
    Column("run_ids_json", JSON, nullable=False),
    Column("policy_id", String, nullable=False),
    Column("policy_name", String, nullable=False),
    Column("policy_version", Integer, nullable=False),
    Column("policy_target_json", JSON, nullable=True),
    Index("ix_table_reconciliations_table_reconciled", "table_uuid", "reconciled_at"),
)
