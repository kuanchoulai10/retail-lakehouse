"""Define the MaintenanceAssessment value object."""

from __future__ import annotations

from base import ValueObject
from context.table_maintenance.application.domain.model.shared.drifted_partition import (
    DriftedPartition,
)
from context.table_maintenance.application.domain.model.shared.maintenance_plan import (
    MaintenancePlan,
)
from context.table_maintenance.application.domain.model.shared.operation_assessment import (
    OperationAssessment,
)


class MaintenanceAssessment(ValueObject):
    """Hold one maintenance run assessment per operation, in canonical execution order.

    ``drifted_partitions`` are the partitions no longer at the desired state of compaction, with
    since when, whatever the compaction's reason: a cooldown or a needs-manual-intervention mark
    does not hide them. It is empty when the policy has no ``rewrite_data_files`` block, compacts
    per table, or the assessment measured nothing (a manual run).
    """

    operations: tuple[OperationAssessment, ...] = ()
    drifted_partitions: tuple[DriftedPartition, ...] = ()

    def plan(self) -> MaintenancePlan:
        """Return the maintenance plan made of the due operations."""
        return MaintenancePlan(operations=tuple(a.planned for a in self.operations if a.planned is not None))
