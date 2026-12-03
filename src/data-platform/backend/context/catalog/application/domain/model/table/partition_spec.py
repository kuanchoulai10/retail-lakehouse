"""Define the PartitionSpec value object."""

from __future__ import annotations

from typing import TYPE_CHECKING

from base import InvariantViolation, ValueObject
from context.catalog.application.domain.model.table.partition_field import PartitionField
from context.catalog.application.domain.model.table.partition_transform import PartitionTransform
from context.catalog.application.domain.model.table.partition_transform_kind import PartitionTransformKind

if TYPE_CHECKING:
    from collections.abc import Sequence

    from context.catalog.application.domain.model.shared import Schema

_FIRST_PARTITION_FIELD_ID = 1000
_NAME_SUFFIX = {PartitionTransformKind.BUCKET: "bucket", PartitionTransformKind.TRUNCATE: "trunc"}


def _field_name(source: str, transform: PartitionTransform) -> str:
    """Name a partition field the way Iceberg does by default: ``id``, ``ts_day``, ``id_bucket``, ``s_trunc``."""
    if transform.kind is PartitionTransformKind.IDENTITY:
        return source
    return f"{source}_{_NAME_SUFFIX.get(transform.kind, transform.kind)}"


class PartitionSpec(ValueObject):
    """One partition spec of a table, by its id; no fields means it partitions nothing."""

    spec_id: int
    fields: tuple[PartitionField, ...]

    @classmethod
    def unpartitioned(cls) -> PartitionSpec:
        """Return the spec of an unpartitioned table."""
        return cls(spec_id=0, fields=())

    @classmethod
    def for_new_table(cls, schema: Schema, fields: Sequence[tuple[str, str]]) -> PartitionSpec:
        """Build spec 0 of a table being created from (source column, transform text) pairs.

        Each field reads a top-level column of ``schema`` by name, then its transform through
        ``PartitionTransform.parse``; it gets field id 1000, 1001, ... in the order given, and the
        name Iceberg's writers give by default. An unknown column or transform raises InvariantViolation.
        """
        built = []
        for index, (source_column, transform_text) in enumerate(fields):
            source = schema.field_named(source_column)
            if source is None:
                raise InvariantViolation(f"partition source column {source_column!r} is not a schema field")
            transform = PartitionTransform.parse(transform_text)
            built.append(
                PartitionField(
                    source_id=source.id,
                    field_id=_FIRST_PARTITION_FIELD_ID + index,
                    name=_field_name(source.name, transform),
                    transform=transform,
                )
            )
        return cls(spec_id=0, fields=tuple(built))
