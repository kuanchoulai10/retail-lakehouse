"""Domain vocabulary shared by several aggregates: an Iceberg schema, its fields and kinds, the id component rules."""

from __future__ import annotations

from context.catalog.application.domain.model.shared.reject_blank import reject_blank
from context.catalog.application.domain.model.shared.reject_invalid_namespace_path import (
    reject_invalid_namespace_path,
)
from context.catalog.application.domain.model.shared.reject_unit_separator import (
    reject_unit_separator,
)
from context.catalog.application.domain.model.shared.schema import Schema
from context.catalog.application.domain.model.shared.schema_field import SchemaField
from context.catalog.application.domain.model.shared.schema_field_at_path import SchemaFieldAtPath
from context.catalog.application.domain.model.shared.schema_field_kind import SchemaFieldKind

__all__ = [
    "Schema",
    "SchemaField",
    "SchemaFieldAtPath",
    "SchemaFieldKind",
    "reject_blank",
    "reject_invalid_namespace_path",
    "reject_unit_separator",
]
