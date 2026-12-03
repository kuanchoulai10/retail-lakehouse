"""Test the PartitionSpec value object's factory for a table being created."""

from __future__ import annotations

import pytest

from base import InvariantViolation
from context.catalog.application.domain.model.shared import Schema, SchemaField
from context.catalog.application.domain.model.table import (
    PartitionSpec,
    PartitionTransform,
    PartitionTransformKind,
)

SCHEMA = Schema(
    schema_id=0,
    fields=(
        SchemaField(id=1, name="id", type="long", required=True, doc=None),
        SchemaField(id=2, name="ts", type="timestamptz", required=False, doc=None),
        SchemaField(id=3, name="s", type="string", required=False, doc=None),
    ),
)


def test_for_new_table_numbers_fields_from_1000_and_names_them_by_default():
    """Spec 0 numbers its fields 1000, 1001, ... in the order given and names each the way Iceberg does by default."""
    spec = PartitionSpec.for_new_table(
        SCHEMA,
        [
            ("id", "identity"),
            ("ts", "year"),
            ("ts", "month"),
            ("ts", "day"),
            ("ts", "hour"),
            ("id", "bucket[16]"),
            ("s", "truncate[4]"),
            ("s", "void"),
        ],
    )

    assert spec.spec_id == 0
    assert [(f.source_id, f.field_id, f.name, f.transform) for f in spec.fields] == [
        (1, 1000, "id", PartitionTransform(kind=PartitionTransformKind.IDENTITY)),
        (2, 1001, "ts_year", PartitionTransform(kind=PartitionTransformKind.YEAR)),
        (2, 1002, "ts_month", PartitionTransform(kind=PartitionTransformKind.MONTH)),
        (2, 1003, "ts_day", PartitionTransform(kind=PartitionTransformKind.DAY)),
        (2, 1004, "ts_hour", PartitionTransform(kind=PartitionTransformKind.HOUR)),
        (1, 1005, "id_bucket", PartitionTransform(kind=PartitionTransformKind.BUCKET, argument=16)),
        (3, 1006, "s_trunc", PartitionTransform(kind=PartitionTransformKind.TRUNCATE, argument=4)),
        (3, 1007, "s_void", PartitionTransform(kind=PartitionTransformKind.VOID)),
    ]


def test_for_new_table_with_no_fields_is_unpartitioned():
    """No partition fields give spec 0 with no fields."""
    assert PartitionSpec.for_new_table(SCHEMA, []) == PartitionSpec.unpartitioned()


def test_for_new_table_refuses_an_unknown_column():
    """A partition field must read a top-level column of the schema, by name."""
    with pytest.raises(InvariantViolation) as refused:
        PartitionSpec.for_new_table(SCHEMA, [("id", "identity"), ("nope", "identity")])

    assert str(refused.value) == "partition source column 'nope' is not a schema field"


def test_for_new_table_checks_the_column_before_the_transform():
    """A field naming an unknown column with an unknown transform is refused for its column, as the form was."""
    with pytest.raises(InvariantViolation) as refused:
        PartitionSpec.for_new_table(SCHEMA, [("nope", "weekly")])

    assert str(refused.value) == "partition source column 'nope' is not a schema field"


def test_for_new_table_refuses_an_unknown_transform():
    """A transform that is not Iceberg's is refused with the parser's text."""
    with pytest.raises(InvariantViolation, match="partition transform 'weekly' is not one of"):
        PartitionSpec.for_new_table(SCHEMA, [("id", "weekly")])
