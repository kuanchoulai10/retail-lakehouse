"""Define the assess_manual_maintenance domain service."""

from __future__ import annotations

from typing import TYPE_CHECKING

from context.table_maintenance.application.domain.model.shared import (
    AssessmentReason,
    MaintenanceAssessment,
    MaintenanceOperation,
    OperationAssessment,
    PlannedOperation,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


def assess_manual_maintenance(requested: Sequence[MaintenanceOperation]) -> MaintenanceAssessment:
    """Assess a manual run: each requested operation is due on the whole table, the others are not requested.

    Nothing is measured, so no operation carries measurements and no partition is tracked. An
    operation requested twice is planned once, and the plan follows the operation order.
    """
    wanted = set(requested)
    return MaintenanceAssessment(
        operations=tuple(
            OperationAssessment(
                operation=op,
                reason=AssessmentReason.MANUALLY_REQUESTED,
                planned=PlannedOperation(operation=op),
            )
            if op in wanted
            else OperationAssessment(operation=op, reason=AssessmentReason.NOT_REQUESTED)
            for op in MaintenanceOperation.ordered()
        ),
        drifted_partitions=(),
    )
