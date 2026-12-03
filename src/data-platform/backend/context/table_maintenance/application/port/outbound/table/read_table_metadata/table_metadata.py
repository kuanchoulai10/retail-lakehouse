"""Define the TableMetadata."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime


@dataclass(frozen=True)
class TableMetadata:
    """A table located in the catalog, with its Iceberg table-uuid.

    ``last_committed_at`` is the commit time of the table's newest snapshot as an
    aware UTC datetime, or None when it has none.
    """

    catalog: str
    namespace: str
    table: str
    table_uuid: str
    last_committed_at: datetime | None = None
