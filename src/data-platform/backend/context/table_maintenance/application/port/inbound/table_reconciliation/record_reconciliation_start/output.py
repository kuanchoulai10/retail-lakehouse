"""Define the RecordReconciliationStartUseCaseOutput."""

from __future__ import annotations

from base import UseCaseOutput


class RecordReconciliationStartUseCaseOutput(UseCaseOutput):
    """Report whether the plan start was recorded now, or had been recorded the same way before."""

    recorded: bool
