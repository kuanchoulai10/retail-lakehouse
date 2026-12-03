"""Test the domain observation the mapper builds from a PyIceberg table, and when each partition was last written."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from pyiceberg.manifest import (
    DataFile,
    DataFileContent,
    FileFormat,
    ManifestEntry,
    ManifestEntryStatus,
)
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.table.snapshots import Operation, Summary
from pyiceberg.transforms import IdentityTransform
from pyiceberg.typedef import Record
from pyiceberg.types import NestedField, StringType

from context.table_maintenance.adapter.outbound.table.pyiceberg import (
    observation_from_table,
)
from context.table_maintenance.application.port.outbound.table import (
    ManifestStats,
    PartitionFieldInfo,
    PartitionSpecInfo,
    PartitionStats,
    SnapshotInfo,
)

if TYPE_CHECKING:
    from pyiceberg.table import Table

T1 = 1_767_225_600_000
T2 = T1 + 60_000
T3 = T1 + 120_000
PLUS_2 = timezone(timedelta(hours=2))

SCHEMA = Schema(NestedField(3, "region", StringType(), required=False))
REGION_SPEC = PartitionSpec(PartitionField(3, 1000, IdentityTransform(), "region"), spec_id=0)


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _entry(  # noqa: ANN202, PLR0913
    partition: tuple[Any, ...],
    snapshot_id: int | None,
    content: DataFileContent = DataFileContent.DATA,
    size: int = 10,
    records: int = 1,
    file_format: FileFormat = FileFormat.PARQUET,
):
    data_file = DataFile.from_args(
        content=content,
        partition=Record(*partition),
        file_size_in_bytes=size,
        record_count=records,
        file_format=file_format,
    )
    data_file.spec_id = 0
    return ManifestEntry.from_args(status=ManifestEntryStatus.ADDED, snapshot_id=snapshot_id, data_file=data_file)


def _snapshot(snapshot_id: int, timestamp_ms: int, operation: Operation = Operation.APPEND) -> SimpleNamespace:
    return SimpleNamespace(snapshot_id=snapshot_id, timestamp_ms=timestamp_ms, summary=Summary(operation))


def _manifest(entries: list[ManifestEntry], length: int = 10, counts: tuple[Any, Any, Any] = (None, None, None)):  # noqa: ANN202
    added, existing, deleted = counts
    return SimpleNamespace(
        manifest_length=length,
        added_files_count=added,
        existing_files_count=existing,
        deleted_files_count=deleted,
        partition_spec_id=0,
        fetch_manifest_entry=lambda io, discard_deleted=True: entries,
    )


def _table(  # noqa: PLR0913
    entries: list[ManifestEntry],
    snapshots: list[SimpleNamespace],
    *,
    manifests: list[SimpleNamespace] | None = None,
    current_snapshot_id: int | None = None,
    specs: list[PartitionSpec] | None = None,
    properties: dict[str, str] | None = None,
) -> SimpleNamespace:
    manifest_files = [_manifest(entries)] if manifests is None else manifests
    by_id = {s.snapshot_id: s for s in snapshots}
    current = None
    if snapshots:
        current_id = snapshots[-1].snapshot_id if current_snapshot_id is None else current_snapshot_id
        current = SimpleNamespace(snapshot_id=current_id, manifests=lambda io: manifest_files, timestamp_ms=0)
    return SimpleNamespace(
        io=None,
        metadata=SimpleNamespace(
            table_uuid="u",
            properties={} if properties is None else properties,
            partition_specs=[] if specs is None else specs,
            schemas=[SCHEMA],
            snapshots=snapshots,
            snapshot_by_id=by_id.get,
        ),
        schema=lambda: SCHEMA,
        current_snapshot=lambda: current,
    )


def _last_written(table: SimpleNamespace) -> dict[tuple[Any, ...], datetime | None]:
    observation = observation_from_table(cast("Table", table))
    return {p.values: p.last_written_at for p in observation.partitions}


def _every_part() -> SimpleNamespace:
    """Return a table of one region partition, three snapshots and two manifests without entry counts."""
    entries = [
        *(_entry(("eu",), None, size=1024, records=0) for _ in range(4)),
        _entry(("eu",), None, DataFileContent.POSITION_DELETES, records=0),
        *(_entry(("eu",), None, DataFileContent.EQUALITY_DELETES, records=0) for _ in range(2)),
    ]
    return _table(
        entries,
        [
            _snapshot(6, _ms(datetime(2026, 10, 1, 10, tzinfo=PLUS_2))),
            _snapshot(7, _ms(datetime(2026, 10, 2, 10, tzinfo=UTC))),
            _snapshot(8, _ms(datetime(2026, 10, 3, 10, tzinfo=UTC))),
        ],
        manifests=[_manifest(entries, length=100), _manifest([], length=200)],
        current_snapshot_id=7,
        specs=[REGION_SPEC],
        properties={"write.target-file-size-bytes": "1024"},
    )


def test_partition_last_written_at_is_the_newest_adding_snapshot() -> None:
    """A partition was last written by the newest snapshot that added one of its live files."""
    table = _table(
        [_entry(("a",), 1), _entry(("a",), 2), _entry(("b",), 1)],
        [_snapshot(1, T1), _snapshot(2, T2)],
    )

    assert _last_written(table) == {
        ("a",): datetime(2026, 1, 1, 0, 1, tzinfo=UTC),
        ("b",): datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
    }


def test_last_written_at_is_none_when_the_snapshot_is_gone() -> None:
    """A partition whose files came from an expired snapshot has no known last write."""
    table = _table([_entry(("a",), 99)], [_snapshot(1, T1)])

    assert _last_written(table) == {("a",): None}


def test_delete_files_count_as_writes() -> None:
    """A delete file added to a partition is a write to it."""
    table = _table(
        [_entry(("a",), 1), _entry(("a",), 2, DataFileContent.POSITION_DELETES)],
        [_snapshot(1, T1), _snapshot(2, T2, Operation.DELETE)],
    )

    assert _last_written(table) == {("a",): datetime(2026, 1, 1, 0, 1, tzinfo=UTC)}


def test_compaction_snapshots_are_not_writes() -> None:
    """Files a compaction (a replace snapshot) added do not make the partition recently written."""
    table = _table(
        [_entry(("a",), 3), _entry(("b",), 3), _entry(("b",), 2)],
        [_snapshot(1, T1), _snapshot(2, T2), _snapshot(3, T3, Operation.REPLACE)],
    )

    assert _last_written(table) == {("a",): None, ("b",): datetime(2026, 1, 1, 0, 1, tzinfo=UTC)}


# --- the domain observation (moved from the service's gateway conversion) ---


def test_converts_every_part_of_the_observation():
    """Every part of the table is converted to the domain observation."""
    result = observation_from_table(cast("Table", _every_part()))
    assert result.table_uuid == "u"
    assert result.properties == {"write.target-file-size-bytes": "1024"}
    assert result.current_snapshot_id == 7
    assert result.specs == (
        PartitionSpecInfo(
            spec_id=0,
            fields=(
                PartitionFieldInfo(
                    field_id=1000, name="region", source_column="region", source_type="string", transform="identity"
                ),
            ),
        ),
    )
    assert result.partitions == (
        PartitionStats(
            spec_id=0,
            values=("eu",),
            data_file_count=4,
            position_delete_file_count=1,
            equality_delete_file_count=2,
            total_data_file_size_bytes=4096,
        ),
    )
    assert result.manifests == (ManifestStats(length_bytes=100), ManifestStats(length_bytes=200))
    assert [s.snapshot_id for s in result.snapshots] == [6, 7, 8]


def test_committed_at_becomes_aware_utc():
    """Snapshot commit times become timezone aware in UTC."""
    result = observation_from_table(cast("Table", _every_part()))
    assert result.snapshots[0] == SnapshotInfo(snapshot_id=6, committed_at=datetime(2026, 10, 1, 8, 0, tzinfo=UTC))
    assert result.snapshots[1].committed_at == datetime(2026, 10, 2, 10, tzinfo=UTC)
    assert result.snapshots[2].committed_at == datetime(2026, 10, 3, 10, tzinfo=UTC)
    assert all(s.committed_at.utcoffset() == timedelta(0) for s in result.snapshots)


def test_empty_observation_converts_to_empty_tuples():
    """A table without specs, snapshots or files gives empty tuples."""
    result = observation_from_table(cast("Table", _table([], [])))
    assert result.specs == result.partitions == result.manifests == ()
    assert result.snapshots == ()
    assert result.current_snapshot_id is None


def test_partition_last_written_at_becomes_aware_utc():
    """A partition's last write time becomes timezone aware in UTC; an unknown one stays None."""
    table = _table(
        [_entry(("eu",), 1), _entry(("us",), 99), _entry(("ap",), 2)],
        [
            _snapshot(1, _ms(datetime(2026, 10, 1, 10, tzinfo=PLUS_2))),
            _snapshot(2, _ms(datetime(2026, 10, 1, 11, tzinfo=UTC)), Operation.REPLACE),
        ],
    )
    result = _last_written(table)
    assert [result[("eu",)], result[("us",)], result[("ap",)]] == [datetime(2026, 10, 1, 8, tzinfo=UTC), None, None]
    written = result[("eu",)]
    assert written is not None
    assert written.utcoffset() == timedelta(0)


def test_converter_defaults_missing_counts_to_zero():
    """Partitions without records or deletion vectors, and manifests the list gives no entry counts, read zeros."""
    result = observation_from_table(cast("Table", _every_part()))
    partition = result.partitions[0]
    assert (
        partition.data_record_count,
        partition.position_delete_record_count,
        partition.equality_delete_record_count,
        partition.deletion_vector_count,
    ) == (0, 0, 0, 0)
    assert all((m.added_entries, m.existing_entries, m.deleted_entries) == (0, 0, 0) for m in result.manifests)


def test_converter_carries_the_record_deletion_vector_and_entry_counts():
    """The record, deletion vector and entry counts of a partition and a manifest reach the domain observation."""
    entries = [
        _entry(("eu",), None, records=30),
        _entry(("eu",), None, DataFileContent.POSITION_DELETES, records=4),
        _entry(("eu",), None, DataFileContent.POSITION_DELETES, records=6, file_format=FileFormat.PUFFIN),
        _entry(("eu",), None, DataFileContent.EQUALITY_DELETES, records=7),
    ]
    result = observation_from_table(
        cast(
            "Table",
            _table(entries, [_snapshot(1, T1)], manifests=[_manifest(entries, length=100, counts=(3, 2, 1))]),
        )
    )
    assert (
        result.partitions[0].data_record_count,
        result.partitions[0].position_delete_record_count,
        result.partitions[0].equality_delete_record_count,
        result.partitions[0].deletion_vector_count,
    ) == (30, 10, 7, 1)
    assert result.manifests == (
        ManifestStats(length_bytes=100, added_entries=3, existing_entries=2, deleted_entries=1),
    )
