"""Define the ListTableReconciliationsUseCaseOutput."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from base import UseCaseOutput


class ListTableReconciliationsUseCaseOutput(UseCaseOutput):
    """Carry the result of the request to list the reconciliations of a table."""

    class Measurement(UseCaseOutput):
        """One measurement of an operation; threshold, comparison and met are None for context."""

        key: str
        observed: int
        unit: str
        threshold: int | None
        comparison: str | None
        met: bool | None

    class Assessment(UseCaseOutput):
        """The maintenance run assessment of one operation: its reason, whether it is due, and the evidence.

        ``next_eligible_at`` is when a run held by its cooldown or backoff, or waiting for writes, may
        run again; ``last_run_at`` and ``consecutive_failures`` are the operation's last run and failed
        runs in a row; ``intervention_reason`` says why it needs manual intervention;
        ``last_written_at`` is, waiting for writes, the latest write among the waiting partitions.
        ``run_id`` is the run a started plan started for it, else None.
        """

        operation: str
        reason: str
        due: bool
        measurements: tuple[ListTableReconciliationsUseCaseOutput.Measurement, ...]
        next_eligible_at: datetime | None
        last_run_at: datetime | None
        consecutive_failures: int
        intervention_reason: str | None
        last_written_at: datetime | None
        run_id: str | None

    class DriftedPartition(UseCaseOutput):
        """A partition off the desired state of compaction, by its spec id and values, and since when."""

        spec_id: int
        values: tuple[Any, ...]
        since: datetime

    class PolicyTarget(UseCaseOutput):
        """Where the policy a reconciliation used was attached."""

        type: str
        path: tuple[str, ...]

    class TableReconciliation(UseCaseOutput):
        """One reconciliation of the listing.

        ``policy_id`` is the ``mp-`` id of the policy the reconciliation used and ``policy_name``
        that policy's current name, or, when ``policy_deleted`` says the policy has been deleted
        since, the name it had when the reconciliation was recorded. ``plan_start`` says what became of
        the start of its maintenance plan (``pending``, ``started``, ``start_failed``, ``not_started`` or
        ``nothing_to_start``); ``drifted_partitions`` are the partitions off the desired state of
        compaction as of this reconciliation.
        """

        reconciliation_id: str
        table_uuid: str
        reconciled_at: datetime
        wake_reasons: dict[str, int]
        dry_run: bool
        outcome: str
        skip_reason: str | None
        assessments: tuple[ListTableReconciliationsUseCaseOutput.Assessment, ...]
        drifted_partitions: tuple[ListTableReconciliationsUseCaseOutput.DriftedPartition, ...]
        plan_start: str
        policy_id: str
        policy_name: str
        policy_deleted: bool
        policy_version: int
        policy_target: ListTableReconciliationsUseCaseOutput.PolicyTarget | None

    items: tuple[TableReconciliation, ...]
