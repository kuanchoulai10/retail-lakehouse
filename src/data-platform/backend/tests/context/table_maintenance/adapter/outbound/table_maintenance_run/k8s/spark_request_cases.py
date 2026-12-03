"""Define the jobs whose Spark request the golden file pins."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from context.table_maintenance.application.port.outbound.table_maintenance_run import (
    ExpireSnapshotsJob,
    JobPartitionField,
    JobPartitionSpec,
    RemoveOrphanFilesJob,
    RewriteDataFilesJob,
    RewriteManifestsJob,
)

TAIPEI = timezone(timedelta(hours=8))
PLATFORM_DEFAULT_TARGET_SIZE = 536870912


@dataclass(frozen=True)
class SparkRequestCase:
    """One job the submit port is given, and the catalog it runs in."""

    name: str
    job: RewriteDataFilesJob | RewriteManifestsJob | ExpireSnapshotsJob | RemoveOrphanFilesJob
    catalog: str = "iceberg"


def _field(column: str, source_type: str, transform: str) -> JobPartitionField:
    return JobPartitionField(source_column=column, source_type=source_type, transform=transform)


def _default_compaction(*partitions: JobPartitionSpec) -> RewriteDataFilesJob:
    """Return the platform default policy's compaction of ``partitions`` (none: the whole table)."""
    return RewriteDataFilesJob(
        target_file_size_bytes=PLATFORM_DEFAULT_TARGET_SIZE,
        partitions=partitions,
        min_input_files=2,
        partial_progress_enabled=True,
    )


SPARK_REQUEST_CASES: tuple[SparkRequestCase, ...] = (
    SparkRequestCase(
        "compaction_every_option",
        RewriteDataFilesJob(
            target_file_size_bytes=PLATFORM_DEFAULT_TARGET_SIZE,
            strategy="sort",
            sort_order="id DESC NULLS LAST, ts",
            min_input_files=4,
            partial_progress_enabled=True,
            partial_progress_max_commits=7,
            max_concurrent_file_group_rewrites=3,
            rewrite_all=False,
            delete_file_threshold=2,
            remove_dangling_deletes=True,
            max_file_group_size_bytes=1073741824,
        ),
    ),
    SparkRequestCase("compaction_platform_default", _default_compaction()),
    SparkRequestCase("compaction_left_out_with_table_size", RewriteDataFilesJob(target_file_size_bytes=134217728)),
    SparkRequestCase(
        "compaction_quote_and_backslash",
        _default_compaction(
            JobPartitionSpec(
                spec_id=0, fields=(_field("region", "string", "identity"),), values=(("o'neil",), ("a\\b",))
            )
        ),
    ),
    SparkRequestCase(
        "compaction_day_and_bucket",
        _default_compaction(
            JobPartitionSpec(
                spec_id=0,
                fields=(_field("ts", "timestamptz", "day"), _field("id", "long", "bucket[16]")),
                values=((20385, 7), (20386, 0)),
            )
        ),
    ),
    SparkRequestCase(
        "compaction_evolved_spec",
        _default_compaction(
            JobPartitionSpec(spec_id=0, fields=(_field("region", "string", "identity"),), values=(("eu",),)),
            JobPartitionSpec(spec_id=1, fields=(_field("ts", "timestamptz", "day"),), values=((20385,), (20384,))),
        ),
    ),
    SparkRequestCase(
        "compaction_month_year_hour",
        _default_compaction(
            JobPartitionSpec(
                spec_id=0,
                fields=(_field("d", "date", "month"), _field("y", "date", "year"), _field("t", "timestamp", "hour")),
                values=((681, 56, 489240),),
            )
        ),
    ),
    SparkRequestCase(
        "compaction_scalar_values_and_null",
        _default_compaction(
            JobPartitionSpec(
                spec_id=0,
                fields=(
                    _field("name", "string", "truncate[4]"),
                    _field("flag", "boolean", "identity"),
                    _field("price", "decimal(10, 2)", "identity"),
                    _field("score", "double", "identity"),
                    _field("seq", "long", "identity"),
                    _field("note", "string", "identity"),
                ),
                values=(("abcd", True, "12.50", 1.5, 9000000000, None),),
            )
        ),
    ),
    SparkRequestCase(
        "compaction_nested_column_and_backtick_catalog",
        _default_compaction(
            JobPartitionSpec(
                spec_id=0,
                fields=(_field("a.b", "int", "identity"), _field("a.c", "long", "bucket[4]")),
                values=((3, 1),),
            )
        ),
        catalog="ice`berg",
    ),
    SparkRequestCase("manifests_with_caching", RewriteManifestsJob(use_caching=False)),
    SparkRequestCase("manifests_left_out", RewriteManifestsJob()),
    SparkRequestCase(
        "expiry_with_options",
        ExpireSnapshotsJob(
            older_than=datetime(2026, 10, 22, 20, 15, 30, 123456, tzinfo=TAIPEI),
            retain_last=4,
            max_concurrent_deletes=8,
            stream_results=True,
        ),
    ),
    SparkRequestCase(
        "expiry_left_out_with_table_retention",
        ExpireSnapshotsJob(older_than=datetime(2026, 10, 24, 19, 15, 30, 123456, tzinfo=TAIPEI), retain_last=3),
    ),
    SparkRequestCase(
        "orphans_with_options",
        RemoveOrphanFilesJob(
            older_than=datetime(2026, 10, 22, 20, 15, 30, 123456, tzinfo=TAIPEI),
            max_concurrent_deletes=4,
            prefix_mismatch_mode="IGNORE",
        ),
    ),
    SparkRequestCase(
        "orphans_left_out",
        RemoveOrphanFilesJob(older_than=datetime(2026, 10, 21, 20, 15, 30, 123456, tzinfo=TAIPEI)),
    ),
)
