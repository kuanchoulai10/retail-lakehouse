"""Map a PyIceberg table to the domain TableObservation."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pyiceberg.manifest import DataFileContent, FileFormat
from pyiceberg.table.snapshots import Operation

from context.table_maintenance.adapter.outbound.table.pyiceberg.partition_value_to_primitive import (
    partition_value_to_primitive,
)
from context.table_maintenance.application.port.outbound.table import (
    ManifestStats,
    PartitionFieldInfo,
    PartitionSpecInfo,
    PartitionStats,
    SnapshotInfo,
    TableObservation,
)

if TYPE_CHECKING:
    from pyiceberg.manifest import ManifestFile
    from pyiceberg.partitioning import PartitionSpec
    from pyiceberg.schema import Schema
    from pyiceberg.table import Table
    from pyiceberg.types import IcebergType


def observation_from_table(table: Table) -> TableObservation:
    """Build the observation of a table's current snapshot, every time aware UTC.

    A manifest list that leaves a manifest's entry counts unset reads them as 0.
    """
    metadata = table.metadata
    snapshot = table.current_snapshot()
    manifests: tuple[ManifestStats, ...] = ()
    partitions: tuple[PartitionStats, ...] = ()
    if snapshot is not None:
        manifest_files = snapshot.manifests(table.io)
        manifests = tuple(
            ManifestStats(
                length_bytes=m.manifest_length,
                added_entries=m.added_files_count or 0,
                existing_entries=m.existing_files_count or 0,
                deleted_entries=m.deleted_files_count or 0,
            )
            for m in manifest_files
        )
        partitions = _partition_stats(table, manifest_files)
    return TableObservation(
        table_uuid=str(metadata.table_uuid),
        properties=dict(metadata.properties),
        current_snapshot_id=snapshot.snapshot_id if snapshot else None,
        specs=tuple(spec_of(table, spec) for spec in metadata.partition_specs),
        partitions=partitions,
        manifests=manifests,
        snapshots=tuple(
            SnapshotInfo(snapshot_id=s.snapshot_id, committed_at=_utc_ms(s.timestamp_ms)) for s in metadata.snapshots
        ),
    )


def spec_of(table: Table, spec: PartitionSpec) -> PartitionSpecInfo:
    """Describe a partition spec, naming each field's source column and type."""
    return PartitionSpecInfo(
        spec_id=spec.spec_id,
        fields=tuple(
            PartitionFieldInfo(
                field_id=f.field_id,
                name=f.name,
                source_column=_source_column(table, f.source_id),
                source_type=str(_source_field_type(table, f.source_id)),
                transform=str(f.transform),
            )
            for f in spec.fields
        ),
    )


def _schemas(table: Table) -> list[Schema]:
    current = table.schema()
    others = [s for s in table.metadata.schemas if s.schema_id != current.schema_id]
    return [current, *reversed(others)]


def _source_column(table: Table, source_id: int) -> str:
    for schema in _schemas(table):
        name = schema.find_column_name(source_id)
        if name is not None:
            return name
    raise ValueError(f"Partition source field {source_id} not found in any schema")


def _source_field_type(table: Table, source_id: int) -> IcebergType:
    for schema in _schemas(table):
        if schema.find_column_name(source_id) is not None:
            return schema.find_type(source_id)
    raise ValueError(f"Partition source field {source_id} not found in any schema")


def _partition_stats(table: Table, manifest_files: list[ManifestFile]) -> tuple[PartitionStats, ...]:
    """Count, size and count the records of each partition's live files and say when a writer last added one.

    Position delete files in the Puffin format are deletion vectors: they stay in
    the position delete file count and are also counted apart.

    A partition's last write is the newest commit time of the snapshots that added
    one of its live data or delete files, leaving out compaction's own (``replace``)
    snapshots, which rewrite files but write nothing new; it is None when no such
    snapshot is still in the metadata.
    """
    files: Counter[tuple[int, tuple[Any, ...], str]] = Counter()
    sizes: Counter[tuple[int, tuple[Any, ...]]] = Counter()
    records: Counter[tuple[int, tuple[Any, ...], str]] = Counter()
    vectors: Counter[tuple[int, tuple[Any, ...]]] = Counter()
    written: dict[tuple[int, tuple[Any, ...]], int] = {}
    commit_ms: dict[int | None, int | None] = {}
    seen: set[tuple[int, tuple[Any, ...]]] = set()
    for manifest in manifest_files:
        for entry in manifest.fetch_manifest_entry(table.io, discard_deleted=True):
            data_file = entry.data_file
            key = (
                data_file.spec_id,
                tuple(partition_value_to_primitive(v) for v in data_file.partition),
            )
            seen.add(key)
            content = data_file.content
            files[(*key, content.name)] += 1
            records[(*key, content.name)] += data_file.record_count
            if content == DataFileContent.POSITION_DELETES and data_file.file_format == FileFormat.PUFFIN:
                vectors[key] += 1
            if content == DataFileContent.DATA:
                sizes[key] += data_file.file_size_in_bytes
            if entry.snapshot_id not in commit_ms:
                commit_ms[entry.snapshot_id] = _written_at_ms(table, entry.snapshot_id)
            written_ms = commit_ms[entry.snapshot_id]
            if written_ms is not None and written_ms > written.get(key, -1):
                written[key] = written_ms
    return tuple(
        PartitionStats(
            spec_id=spec_id,
            values=values,
            data_file_count=files[(spec_id, values, DataFileContent.DATA.name)],
            position_delete_file_count=files[(spec_id, values, DataFileContent.POSITION_DELETES.name)],
            equality_delete_file_count=files[(spec_id, values, DataFileContent.EQUALITY_DELETES.name)],
            total_data_file_size_bytes=sizes[(spec_id, values)],
            data_record_count=records[(spec_id, values, DataFileContent.DATA.name)],
            position_delete_record_count=records[(spec_id, values, DataFileContent.POSITION_DELETES.name)],
            equality_delete_record_count=records[(spec_id, values, DataFileContent.EQUALITY_DELETES.name)],
            deletion_vector_count=vectors[(spec_id, values)],
            last_written_at=_optional_utc_ms(written.get((spec_id, values))),
        )
        for spec_id, values in sorted(seen, key=lambda k: (k[0], repr(k[1])))
    )


def _written_at_ms(table: Table, snapshot_id: int | None) -> int | None:
    """Return when the snapshot that added a file was committed, or None if it is gone or is a compaction."""
    if snapshot_id is None:
        return None
    snapshot = table.metadata.snapshot_by_id(snapshot_id)
    if snapshot is None:
        return None
    summary = snapshot.summary
    if summary is not None and summary.operation == Operation.REPLACE:
        return None
    return snapshot.timestamp_ms


def _utc_ms(timestamp_ms: int) -> datetime:
    return datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC)


def _optional_utc_ms(timestamp_ms: int | None) -> datetime | None:
    return None if timestamp_ms is None else _utc_ms(timestamp_ms)
