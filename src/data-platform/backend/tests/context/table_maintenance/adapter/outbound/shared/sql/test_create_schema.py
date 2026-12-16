"""Guard create_schema's list of aggregate SQL packages against drift."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from sqlalchemy import Table, create_engine, inspect

from context.table_maintenance.adapter.outbound.shared.sql import (
    AGGREGATE_SQL_PACKAGES,
    create_schema,
    metadata,
)

BACKEND = Path(__file__).resolve().parents[7]
SHARED_SQL = "context.table_maintenance.adapter.outbound.shared.sql"


def _registered_tables(package: str) -> list[Table]:
    module = importlib.import_module(package)
    values = (getattr(module, name) for name in module.__all__)
    return [v for v in values if isinstance(v, Table) and v.metadata is metadata]


def _sql_packages() -> set[str]:
    return {
        ".".join(init.parent.relative_to(BACKEND).parts)
        for init in (BACKEND / "context" / "table_maintenance" / "adapter" / "outbound").glob("*/sql/__init__.py")
    }


def test_create_schema_lists_every_sql_package_that_defines_tables():
    """The schema creation lists each SQL package that defines tables exactly once."""
    defining = {p for p in _sql_packages() - {SHARED_SQL} if _registered_tables(p)}
    assert set(AGGREGATE_SQL_PACKAGES) == defining
    assert len(AGGREGATE_SQL_PACKAGES) == len(set(AGGREGATE_SQL_PACKAGES))


def test_shared_sql_defines_no_table():
    """shared/sql holds only the metadata, column types and codecs, so it is excluded."""
    assert _registered_tables(SHARED_SQL) == []


def test_create_schema_includes_the_reconciliations_package():
    """The reconciliation records table is created with the control-plane schema."""
    assert "context.table_maintenance.adapter.outbound.table_reconciliation.sql" in AGGREGATE_SQL_PACKAGES


def test_create_schema_creates_the_tables_of_the_eight_aggregates():
    """The schema holds the tables of the eight aggregates, the catalogs and namespaces policies attach to included."""
    assert {package.split(".")[-2] for package in AGGREGATE_SQL_PACKAGES} == {
        "catalog",
        "namespace",
        "catalog_discovery",
        "table",
        "table_discovery_policy",
        "table_maintenance_policy",
        "table_maintenance_run",
        "table_reconciliation",
    }


def test_create_schema_creates_the_table_metrics_table(tmp_path: Path) -> None:
    """The newest metrics of each table are kept in the table_metrics table."""
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    create_schema(engine)
    assert "table_metrics" in inspect(engine).get_table_names()


def test_create_schema_creates_the_catalogs_and_namespaces_tables(tmp_path: Path) -> None:
    """The policies attached to catalogs and namespaces are kept in the catalogs and namespaces tables."""
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    create_schema(engine)
    names = inspect(engine).get_table_names()
    assert "catalogs" in names
    assert "namespaces" in names


def test_every_policy_column_references_its_policy_table() -> None:
    """Each place a policy is attached references the policy, so a policy in use cannot be deleted."""
    for package in AGGREGATE_SQL_PACKAGES:
        importlib.import_module(package)
    for table in ("catalogs", "namespaces", "tables"):
        columns = metadata.tables[table].columns
        assert {fk.target_fullname for fk in columns["discovery_policy_id"].foreign_keys} == {
            "table_discovery_policies.id"
        }, table
        assert {fk.target_fullname for fk in columns["maintenance_policy_id"].foreign_keys} == {
            "table_maintenance_policies.id"
        }, table


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("catalogs", "version"),
        ("namespaces", "version"),
        ("namespaces", "catalog"),
        ("namespaces", "path_json"),
        ("tables", "priority"),
        ("tables", "over_target_partitions_json"),
        ("table_maintenance_runs", "priority"),
        ("table_reconciliations", "assessments_json"),
        ("table_reconciliations", "drifted_partitions_json"),
        ("table_reconciliations", "plan_start"),
        ("table_reconciliations", "run_ids_json"),
    ],
)
def test_tables_columns_current_writers_always_fill_are_not_null(table: str, column: str) -> None:
    """A column every current writer fills is NOT NULL, so a row without it is refused when written, not read."""
    for package in AGGREGATE_SQL_PACKAGES:
        importlib.import_module(package)
    assert metadata.tables[table].columns[column].nullable is False


def test_reconciliations_hold_assessments_not_operations() -> None:
    """A reconciliation row holds its assessments; the operations column it replaced is gone."""
    importlib.import_module("context.table_maintenance.adapter.outbound.table_reconciliation.sql")
    assert "operations_json" not in metadata.tables["table_reconciliations"].columns


def test_no_column_carries_a_server_default() -> None:
    """Every writer fills every not-null column, and the cluster is rebuilt on a schema change, so no default stands in.

    A server default only fills rows written before a column existed, which is compatibility code.
    """
    for package in AGGREGATE_SQL_PACKAGES:
        importlib.import_module(package)
    defaulted = [
        f"{t.name}.{c.name}" for t in metadata.sorted_tables for c in t.columns if c.server_default is not None
    ]
    assert defaulted == []
