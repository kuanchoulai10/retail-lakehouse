"""Define the OperationAssessment value object."""

from __future__ import annotations

from datetime import datetime

from pydantic import NonNegativeInt, model_validator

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

    ``planned`` is set exactly when ``reason`` is due, and an assessment built otherwise is refused.
    An operation not in the policy, or not requested by a manual run, has no measures and no
    evidence. The evidence: ``next_eligible_at`` is when a run held by its cooldown or backoff may
    run again, or, waiting for writes, the earliest time one of the waiting partitions may run;
    ``last_run_at`` and ``consecutive_failures`` are the operation's last run and failed runs in a
    row; ``intervention_reason`` is the reason of the mark that makes it need manual intervention;
    ``last_written_at`` is, waiting for writes, the latest write among the waiting partitions.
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

    @model_validator(mode="after")
    def _planned_exactly_when_due(self) -> OperationAssessment:
        """Refuse a due reason without a planned operation, and a reason not due with one."""
        if self.reason.is_due and self.planned is None:
            msg = f"a {self.reason.value} assessment must have a planned operation"
            raise ValueError(msg)
        if not self.reason.is_due and self.planned is not None:
            msg = f"a {self.reason.value} assessment must not have a planned operation"
            raise ValueError(msg)
        return self

    @property
    def is_due(self) -> bool:
        """Tell whether a run of the operation is due."""
        return self.reason.is_due
