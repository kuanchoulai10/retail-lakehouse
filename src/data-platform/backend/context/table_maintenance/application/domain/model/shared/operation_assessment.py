"""Define the OperationAssessment value object."""

from __future__ import annotations

from datetime import datetime

from pydantic import NonNegativeInt

from base import ValueObject
from context.table_maintenance.application.domain.model.shared.assessment_reason import (
    AssessmentReason,
)
from context.table_maintenance.application.domain.model.shared.maintenance_operation import (
    MaintenanceOperation,
)
from context.table_maintenance.application.domain.model.shared.measurement import (
    Measurement,
)
from context.table_maintenance.application.domain.model.shared.planned_operation import (
    PlannedOperation,
)
from context.table_maintenance.application.domain.model.shared.size_source import (
    SizeSource,
)


class OperationAssessment(ValueObject):
    """Hold the maintenance run assessment of one operation: its reason and the evidence behind it.

    ``planned`` is set iff ``reason`` is due. An operation not in the policy, or not requested by a
    manual run, has no measures and no evidence. The evidence: ``next_eligible_at`` is when a run
    held by its cooldown or backoff may run again, or, waiting for writes, the earliest time one of
    the waiting partitions may run; ``last_run_at`` and ``consecutive_failures`` are the operation's
    last run and failed runs in a row; ``intervention_reason`` is the reason of the mark that makes
    it need manual intervention; ``last_written_at`` is, waiting for writes, the latest write among
    the waiting partitions.
    """

    operation: MaintenanceOperation
    reason: AssessmentReason
    measured: int | None = None
    threshold: int | None = None
    next_eligible_at: datetime | None = None
    qualifying_partitions: int | None = None
    size_bytes: int | None = None
    size_source: SizeSource | None = None
    planned: PlannedOperation | None = None
    measurements: tuple[Measurement, ...] = ()
    last_run_at: datetime | None = None
    consecutive_failures: NonNegativeInt = 0
    intervention_reason: str | None = None
    last_written_at: datetime | None = None

    @property
    def is_due(self) -> bool:
        """Tell whether a run of the operation is due."""
        return self.reason.is_due
