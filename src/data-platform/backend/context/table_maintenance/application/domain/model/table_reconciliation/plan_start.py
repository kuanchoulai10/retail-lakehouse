"""Define the PlanStart enumeration."""

from __future__ import annotations

from enum import StrEnum


class PlanStart(StrEnum):
    """Enumerate what became of the start of a reconciliation's maintenance plan.

    ``pending`` until the runs are started; then ``started``, ``start_failed`` or ``not_started``
    (the plan was given up before its start). ``nothing_to_start`` when the plan is empty: no
    assessment is due, the pass is a dry run that no manual run asked for (a manual run under a
    dry run still plans the operations it requested), or the table was skipped.
    """

    PENDING = "pending"
    STARTED = "started"
    START_FAILED = "start_failed"
    NOT_STARTED = "not_started"
    NOTHING_TO_START = "nothing_to_start"
