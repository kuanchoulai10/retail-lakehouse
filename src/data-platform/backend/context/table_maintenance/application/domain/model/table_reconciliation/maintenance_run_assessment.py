"""Define the MaintenanceRunAssessment value object."""

from __future__ import annotations

from datetime import datetime

from pydantic import NonNegativeInt

from base import ValueObject
from context.table_maintenance.application.domain.model.shared import (
    AssessmentReason,
    MaintenanceOperation,
    Measurement,
)


class MaintenanceRunAssessment(ValueObject):
    """Record the judgement a reconciliation made for one operation: its reason and the evidence behind it.

    Whether a run then started is not part of it; the reconciliation's plan start says that. The
    evidence: ``next_eligible_at`` is when a run held by its cooldown or backoff may run again, or,
    waiting for writes, the earliest time one of the waiting partitions may run; ``last_run_at`` and
    ``consecutive_failures`` are the operation's last run and failed runs in a row;
    ``intervention_reason`` is the reason of the mark that makes it need manual intervention;
    ``last_written_at`` is, waiting for writes, the latest write among the waiting partitions.
    """

    operation: MaintenanceOperation
    reason: AssessmentReason
    measurements: tuple[Measurement, ...] = ()
    next_eligible_at: datetime | None = None
    last_run_at: datetime | None = None
    last_written_at: datetime | None = None
    consecutive_failures: NonNegativeInt = 0
    intervention_reason: str | None = None

    @property
    def is_due(self) -> bool:
        """Tell whether a run of the operation is due."""
        return self.reason.is_due
