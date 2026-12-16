"""Define the TableReconciliation aggregate root."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import PositiveInt, model_validator

from base import AggregateRoot, ReadOnlyMapping
from context.table_maintenance.application.domain.model.shared import (
    AssessmentReason,
    DriftedPartition,
    MaintenanceOperation,
    PolicyTarget,
    TableId,
    TableMaintenancePolicyId,
    TableMaintenanceRunId,
    TableReconciliationId,
)
from context.table_maintenance.application.domain.model.table_maintenance_policy import TableMaintenancePolicyName
from context.table_maintenance.application.domain.model.table_reconciliation.maintenance_run_assessment import (
    MaintenanceRunAssessment,
)
from context.table_maintenance.application.domain.model.table_reconciliation.plan_start import (
    PlanStart,
)
from context.table_maintenance.application.domain.model.table_reconciliation.plan_start_already_recorded import (
    PlanStartAlreadyRecorded,
)
from context.table_maintenance.application.domain.model.table_reconciliation.reconciliation_outcome import (
    ReconciliationOutcome,
)
from context.table_maintenance.application.domain.model.table_reconciliation.wake_reason import (
    WakeReason,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


def _maintenance_plan(
    assessments: Iterable[MaintenanceRunAssessment], *, dry_run: bool
) -> tuple[MaintenanceOperation, ...]:
    """Return the due assessments' operations; none under a dry run unless a manual run requested them."""
    assessed = tuple(assessments)
    manual = any(a.reason is AssessmentReason.MANUALLY_REQUESTED for a in assessed)
    if dry_run and not manual:
        return ()
    return tuple(a.operation for a in assessed if a.is_due)


class TableReconciliation(AggregateRoot[TableReconciliationId]):
    """Record one pass of the reconciler over a table: its assessments, its drifted partitions and its plan start.

    ``assessments`` hold one maintenance run assessment per operation, in execution order. The
    maintenance plan (``plan_operations``) is the due assessments' operations; a dry run plans none,
    except the operations a manual run requested, and ``dry_run`` stays the policy's flag.
    ``plan_start`` says what became of the plan's start, and ``run_ids`` names the run each planned
    operation started, set exactly when the plan started. ``drifted_partitions`` are the partitions
    off the desired state of compaction as of this reconciliation, and since when.

    ``policy_id``, ``policy_version`` and ``policy_target`` point at the maintenance policy the
    pass assessed with, by its ``mp-`` id, and where it is attached (``None`` for the default with
    nothing attached). The id stays after the policy is renamed or deleted. ``policy_name`` is a
    display-only copy of the policy's name when the record was written, so a record under a
    policy deleted since still reads by name; the relation is the id, never the name.
    """

    id: TableReconciliationId
    table_uuid: TableId
    reconciled_at: datetime
    wake_reasons: ReadOnlyMapping[WakeReason, int]
    dry_run: bool
    outcome: ReconciliationOutcome
    skip_reason: str | None
    assessments: tuple[MaintenanceRunAssessment, ...]
    drifted_partitions: tuple[DriftedPartition, ...]
    plan_start: PlanStart
    run_ids: ReadOnlyMapping[MaintenanceOperation, TableMaintenanceRunId]
    policy_id: TableMaintenancePolicyId
    policy_name: TableMaintenancePolicyName
    policy_version: PositiveInt
    policy_target: PolicyTarget | None

    @model_validator(mode="after")
    def _combinations_that_cannot_happen(self) -> TableReconciliation:
        """Reject combinations of wake reasons, outcome, assessments and plan start that cannot happen."""
        if not self.wake_reasons:
            raise ValueError("a reconciliation needs at least one wake reason")
        if any(count < 1 for count in self.wake_reasons.values()):
            raise ValueError("each wake reason must have been counted at least once")
        if self.outcome is ReconciliationOutcome.SKIPPED:
            if not self.skip_reason:
                raise ValueError("a skipped reconciliation needs a skip reason")
            if self.assessments:
                raise ValueError("a skipped reconciliation assessed no operations")
        elif self.skip_reason is not None:
            raise ValueError("a planned reconciliation has no skip reason")
        self._check_assessments()
        self._check_plan_start()
        return self

    def _check_assessments(self) -> None:
        operations = [a.operation for a in self.assessments]
        if len(operations) != len(set(operations)):
            raise ValueError("a reconciliation makes one assessment per operation")
        position = {op: i for i, op in enumerate(MaintenanceOperation.ordered())}
        if operations != sorted(operations, key=position.__getitem__):
            raise ValueError("assessments are kept in execution order")

    def _check_plan_start(self) -> None:
        planned = self.plan_operations()
        if not planned and self.plan_start is not PlanStart.NOTHING_TO_START:
            raise ValueError("a reconciliation with an empty maintenance plan has nothing to start")
        if planned and self.plan_start is PlanStart.NOTHING_TO_START:
            raise ValueError("a reconciliation with a maintenance plan has something to start")
        if self.plan_start is PlanStart.STARTED:
            if set(self.run_ids) != set(planned):
                raise ValueError("the runs started are those of the maintenance plan, one per operation")
        elif self.run_ids:
            raise ValueError("only a started maintenance plan has runs")
        if len(set(self.run_ids.values())) != len(self.run_ids):
            raise ValueError("each run belongs to one operation")

    @classmethod
    def record(
        cls,
        id: TableReconciliationId,  # noqa: A002
        table_uuid: TableId,
        reconciled_at: datetime,
        wake_reasons: Mapping[WakeReason, int],
        dry_run: bool,  # noqa: FBT001
        outcome: ReconciliationOutcome,
        skip_reason: str | None,
        assessments: Iterable[MaintenanceRunAssessment],
        drifted_partitions: Iterable[DriftedPartition],
        policy_id: TableMaintenancePolicyId,
        policy_name: TableMaintenancePolicyName,
        policy_version: int,
        policy_target: PolicyTarget | None,
    ) -> TableReconciliation:
        """Record a reconciliation, keeping its assessments in execution order.

        Its plan start is ``pending`` when the maintenance plan holds an operation, else
        ``nothing_to_start``.
        """
        position = {op: i for i, op in enumerate(MaintenanceOperation.ordered())}
        ordered = tuple(sorted(assessments, key=lambda a: position[a.operation]))
        planned = _maintenance_plan(ordered, dry_run=dry_run)
        return cls(
            id=id,
            table_uuid=table_uuid,
            reconciled_at=reconciled_at,
            wake_reasons=dict(wake_reasons),
            dry_run=dry_run,
            outcome=outcome,
            skip_reason=skip_reason,
            assessments=ordered,
            drifted_partitions=tuple(drifted_partitions),
            plan_start=PlanStart.PENDING if planned else PlanStart.NOTHING_TO_START,
            run_ids={},
            policy_id=policy_id,
            policy_name=policy_name,
            policy_version=policy_version,
            policy_target=policy_target,
        )

    def plan_operations(self) -> tuple[MaintenanceOperation, ...]:
        """Return the maintenance plan: the due assessments' operations in execution order.

        A skip plans nothing, and so does a dry run unless a manual run requested its operations.
        """
        return _maintenance_plan(self.assessments, dry_run=self.dry_run)

    def record_start(self, run_ids: Mapping[MaintenanceOperation, TableMaintenanceRunId]) -> bool:
        """Record that the plan started, with the run of each planned operation.

        Return ``True`` when this moved a pending start to ``started``, and ``False`` when the start
        was already recorded with the same runs. Raise ``PlanStartAlreadyRecorded`` for any other
        recorded start, and ``InvariantViolation`` when the runs are not one per planned operation.
        """
        if self.plan_start is PlanStart.STARTED and dict(run_ids) == dict(self.run_ids):
            return False
        self._require_pending(PlanStart.STARTED)
        self._assign_together(plan_start=PlanStart.STARTED, run_ids=dict(run_ids))
        return True

    def record_start_failed(self) -> bool:
        """Record that the plan's runs failed to start; ``False`` when that was already recorded."""
        return self._record_plan_start(PlanStart.START_FAILED)

    def record_not_started(self) -> bool:
        """Record that the plan was given up before its start; ``False`` when that was already recorded."""
        return self._record_plan_start(PlanStart.NOT_STARTED)

    def _record_plan_start(self, plan_start: PlanStart) -> bool:
        if self.plan_start is plan_start:
            return False
        self._require_pending(plan_start)
        self.plan_start = plan_start
        return True

    def _require_pending(self, wanted: PlanStart) -> None:
        if self.plan_start is not PlanStart.PENDING:
            msg = (
                f"reconciliation {self.id.value} cannot record its plan start as {wanted.value}: "
                f"it is already {self.plan_start.value}"
            )
            raise PlanStartAlreadyRecorded(msg)
