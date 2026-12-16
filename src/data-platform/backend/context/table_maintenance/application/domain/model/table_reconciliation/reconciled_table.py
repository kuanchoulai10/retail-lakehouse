"""Define the ReconciledTable value object."""

from __future__ import annotations

from base import ValueObject
from context.table_maintenance.application.domain.model.shared import (
    MaintenancePlan,
)
from context.table_maintenance.application.domain.model.table_reconciliation.table_reconciliation import (
    TableReconciliation,
)


class ReconciledTable(ValueObject):
    """Hold what one reconciliation of a table decided: the reconciliation to save and its maintenance plan.

    ``plan`` holds the planned operations with the partitions each one rewrites (empty means the
    whole table); its operations are the reconciliation's ``plan_operations()``.
    """

    reconciliation: TableReconciliation
    plan: MaintenancePlan
