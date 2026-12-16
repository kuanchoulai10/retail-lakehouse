"""Define the RecordReconciliationStartUseCaseInput."""

from __future__ import annotations

from typing import Literal

from base import UseCaseInput


class RecordReconciliationStartUseCaseInput(UseCaseInput):
    """Carry what became of the start of a reconciliation's maintenance plan.

    ``start`` is ``started`` (with ``run_ids``, the ``mr-`` id of the run each planned operation
    started, keyed by operation), ``start_failed`` (the runs could not be created or started) or
    ``not_started`` (the plan was given up before its start).
    """

    reconciliation_id: str
    start: Literal["started", "start_failed", "not_started"]
    run_ids: dict[str, str] = {}
