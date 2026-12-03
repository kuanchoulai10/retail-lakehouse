"""Public API of context.table_maintenance.application.domain.service.table_discovery_policy."""

from __future__ import annotations

from context.table_maintenance.application.domain.service.table_discovery_policy.catalog_could_manage_tables import (  # noqa: E501
    catalog_could_manage_tables,
)
from context.table_maintenance.application.domain.service.table_discovery_policy.decide_table_discovery import (
    decide_table_discovery,
)

__all__ = ["catalog_could_manage_tables", "decide_table_discovery"]
