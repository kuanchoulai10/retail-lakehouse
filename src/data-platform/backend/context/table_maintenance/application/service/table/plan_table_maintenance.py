"""Define the PlanTableMaintenanceService."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from context.table_maintenance.application.domain.model.shared import (
    MaintenanceAssessment,
    MaintenanceOperation,
    MaintenancePlan,
    OperationVerdict,
    PlannedOperation,
    TableId,
    TableMaintenancePolicyId,
    TablePriority,
)
from context.table_maintenance.application.domain.model.table import (
    DEFAULT_OPERATION_COOLDOWNS,
    DEFAULT_PARTITION_SELECTION_SETTINGS,
    AppliedPolicyRef,
    TableStatus,
)
from context.table_maintenance.application.domain.model.table_maintenance_policy import (
    MaintenancePolicyContent,
)
from context.table_maintenance.application.domain.service.table import (
    assess_maintenance,
    group_partitions_by_spec,
    measure_table,
    plan_manual_maintenance,
)
from context.table_maintenance.application.domain.service.table_maintenance_run import build_maintenance_job_content
from context.table_maintenance.application.exceptions import ValidationError
from context.table_maintenance.application.port.inbound.table import (
    PlanTableMaintenanceUseCase,
    PlanTableMaintenanceUseCaseInput,
    PlanTableMaintenanceUseCaseOutput,
)
from context.table_maintenance.application.port.inbound.table_maintenance_policy import (
    ResolveApplicableTableMaintenancePolicyUseCase,
    ResolveApplicableTableMaintenancePolicyUseCaseInput,
    ResolveApplicableTableMaintenancePolicyUseCaseOutput,
)
from context.table_maintenance.application.port.outbound.table import TableMetadataRef
from context.table_maintenance.application.service.shared import policy_target_of, translate_domain_errors
from context.table_maintenance.application.service.table.table_observation_from_gateway import (
    table_observation_from_gateway,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from context.table_maintenance.application.domain.model.shared import SpecPartitions, TableObservation
    from context.table_maintenance.application.domain.model.table import (
        OperationCooldowns,
        PartitionSelectionSettings,
        Table,
    )
    from context.table_maintenance.application.port.outbound.table import (
        ReadTableMetadataGateway,
        TableMetricsStore,
        TablesRepo,
    )

logger = logging.getLogger(__name__)

_SKIP_REASONS = {
    TableStatus.DROPPED: "dropped",
    TableStatus.UNMANAGED: "unmanaged",
    TableStatus.UNDECIDED: "unmanaged",
}


class PlanTableMaintenanceService(PlanTableMaintenanceUseCase):
    """Decide which maintenance operations a table needs right now."""

    def __init__(
        self,
        tables_repo: TablesRepo,
        catalog_gateway: ReadTableMetadataGateway,
        resolve_applicable_policy: ResolveApplicableTableMaintenancePolicyUseCase,
        *,
        metrics_store: TableMetricsStore,
        cooldowns: OperationCooldowns = DEFAULT_OPERATION_COOLDOWNS,
        partition_selection: PartitionSelectionSettings = DEFAULT_PARTITION_SELECTION_SETTINGS,
    ) -> None:
        """Bind the tables repo, the catalog gateway, the applicable policy resolution and the metrics store.

        ``cooldowns`` are the platform's cooldown of each operation and the cap where the doubling
        of a failing operation's cooldown stops. ``partition_selection`` is how many partitions a
        compaction job takes and how long a partition waits after a write.
        """
        self._tables_repo = tables_repo
        self._catalog_gateway = catalog_gateway
        self._resolve_applicable_policy = resolve_applicable_policy
        self._metrics_store = metrics_store
        self._cooldowns = cooldowns
        self._partition_selection = partition_selection

    def execute(self, request: PlanTableMaintenanceUseCaseInput) -> PlanTableMaintenanceUseCaseOutput:
        """Plan the due operations, or the requested ones for a manual trigger.

        ``now`` comes from the caller so that a workflow can supply a deterministic
        time. The result is a skip with a reason when the table is dropped, unmanaged
        (an undecided table is skipped as unmanaged too) or gone from the catalog;
        otherwise it is planned, possibly empty.
        Every plan of a known table resolves the policy that applies to it, whose
        schedule interval, dry run and operation blocks it follows. A plan of a
        managed table first lifts the needs-attention marks set under an earlier
        applicable policy and saves the table when it lifted any. A plan that
        observes the table saves its newest commit when that moves its last commit.
        A plan that observes the table saves its metrics, a skip forgets them.

        Every planned operation starts at the size the table remembers for it, and a due
        compaction rewrites with the policy's rewrite options. A scheduled plan with ``per: partition``
        compacts the selected partitions with their ``where`` clauses, else the whole table; a manual
        run compacts the whole table. A scheduled plan saves the partitions over the target, a dry
        run included. An operation the policy leaves out is never due, and a manual run of it runs
        with the platform's defaults.
        """
        manual = self._parse_manual(request.manual_operations)
        manual_priority = self._parse_manual_priority(request.manual_priority)
        table = self._tables_repo.get(TableId(request.table_uuid))
        if table is None:
            self._forget_metrics(request.table_uuid)
            return _skip_unknown_table()
        applied = self._resolve(table)
        policy = MaintenancePolicyContent.from_primitives(applied.content)
        reason = _SKIP_REASONS.get(table.status)
        if reason is not None:
            self._forget_metrics(request.table_uuid)
            return _skip(reason, applied, policy, table, manual_priority)
        ref = TableMetadataRef(table.name.catalog, table.name.namespace, table.name.table)
        gateway_observation = self._catalog_gateway.observe_table(ref)
        with translate_domain_errors():
            observation = None if gateway_observation is None else table_observation_from_gateway(gateway_observation)
            if observation is None or observation.table_uuid != table.id.value:
                self._forget_metrics(request.table_uuid)
                return _skip("not_found", applied, policy, table, manual_priority)
            self._record_last_commit(table, observation.last_committed_at)
            self._save_metrics(table, observation, request.now)
            self._lift_stale_marks(table, applied, request.now)
            if manual is not None:
                plan = plan_manual_maintenance(manual)
                checks = _manual_checks(manual)
            else:
                assessment = assess_maintenance(
                    table,
                    policy,
                    observation,
                    request.now,
                    cooldowns=self._cooldowns,
                    partition_selection=self._partition_selection,
                )
                self._record_over_target_partitions(table, assessment)
                plan, checks = assessment.plan(), _scheduled_checks(assessment)
                if policy.dry_run:
                    plan = MaintenancePlan()
            return self._render(table, applied, policy, plan, checks, observation, request, manual_priority)

    def _lift_stale_marks(
        self, table: Table, applied: ResolveApplicableTableMaintenancePolicyUseCaseOutput, now: datetime
    ) -> None:
        """Lift the marks set under another policy than ``applied``, on ``table`` and on the stored table.

        The stored table is read again right before it is saved, since the catalog read in between
        is slow and a rename, unmanage or drop may land meanwhile; a table dropped by then is left.
        """
        ref = _applied_policy_ref_of(applied)
        if not table.lift_attention_set_under_another_policy(ref, now):
            return
        stored = self._tables_repo.get(table.id)
        if stored is None or stored.status == TableStatus.DROPPED:
            return
        if stored.lift_attention_set_under_another_policy(ref, now):
            self._tables_repo.update(stored)

    def _record_last_commit(self, table: Table, at: datetime | None) -> None:
        """Write the newest commit the observation saw, when it is newer than the table read.

        Only the last commit is written, and the store applies the same rule again, so a rename,
        unmanage, drop or recorded result landed during the catalog read is never put back.
        """
        if at is not None and table.record_last_commit(at):
            self._tables_repo.record_last_commit(table.id, at)

    def _record_over_target_partitions(self, table: Table, assessment: MaintenanceAssessment) -> None:
        """Write the partitions over the target the assessment found, when they differ from the table read.

        Only that column is written, and the store skips a dropped table, so a rename, unmanage
        or recorded result landed during the catalog read is never put back.
        """
        if table.record_over_target_partitions(assessment.over_target_partitions):
            self._tables_repo.record_over_target_partitions(table.id, assessment.over_target_partitions)

    def _save_metrics(self, table: Table, observation: TableObservation, at: datetime) -> None:
        """Save the metrics ``observation`` shows; a failure to measure or save them is logged and nothing more.

        The metrics only show the table's state, so a metrics problem never stops its maintenance.
        """
        try:
            self._metrics_store.save(measure_table(table.id, observation, at))
        except Exception as exc:
            logger.warning("could not save the metrics of table %s: %s", table.id.value, exc)

    def _forget_metrics(self, table_uuid: str) -> None:
        """Delete the metrics kept for ``table_uuid``; a table that is skipped shows none.

        A failure to delete them is logged and nothing more, as for ``_save_metrics``: the skip stands.
        """
        try:
            self._metrics_store.delete(TableId(table_uuid))
        except Exception as exc:
            logger.warning("could not delete the metrics of table %s: %s", table_uuid, exc)

    def _resolve(self, table: Table) -> ResolveApplicableTableMaintenancePolicyUseCaseOutput:
        return self._resolve_applicable_policy.execute(
            ResolveApplicableTableMaintenancePolicyUseCaseInput(
                catalog=table.name.catalog,
                table_uuid=table.id.value,
                namespace=table.name.namespace,
                table=table.name.table,
            )
        )

    def _render(
        self,
        table: Table,
        applied: ResolveApplicableTableMaintenancePolicyUseCaseOutput,
        policy: MaintenancePolicyContent,
        plan: MaintenancePlan,
        checks: tuple[PlanTableMaintenanceUseCaseOutput.Check, ...],
        observation: TableObservation,
        request: PlanTableMaintenanceUseCaseInput,
        manual_priority: TablePriority | None,
    ) -> PlanTableMaintenanceUseCaseOutput:
        properties = observation.properties
        operations = tuple(
            PlanTableMaintenanceUseCaseOutput.Operation(
                operation=planned.operation.value,
                content=build_maintenance_job_content(
                    planned.operation,
                    policy,
                    properties,
                    request.now,
                    _partitions_of(table, planned, observation),
                ).to_primitives(),
                start_size=table.operation_state(planned.operation).start_size().value,
            )
            for planned in plan.operations
        )
        return PlanTableMaintenanceUseCaseOutput(
            status="planned",
            reason=None,
            schedule_interval_seconds=_interval(policy),
            catalog_commit_debounce_seconds=_debounce(policy),
            table_name=table.name.fully_qualified(),
            operations=operations,
            dry_run=policy.dry_run,
            checks=checks,
            policy_id=applied.policy_id,
            policy_name=applied.policy_name,
            policy_version=applied.version,
            policy_target=applied.target,
            priority=_priority_of(table, manual_priority),
        )

    @staticmethod
    def _parse_manual(raw: Sequence[str] | None) -> list[MaintenanceOperation] | None:
        if raw is None:
            return None
        if not raw:
            raise ValidationError("manual_operations must not be empty")
        try:
            return [MaintenanceOperation(op) for op in raw]
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    @staticmethod
    def _parse_manual_priority(raw: str | None) -> TablePriority | None:
        if raw is None:
            return None
        try:
            return TablePriority(raw)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc


def _applied_policy_ref_of(applied: ResolveApplicableTableMaintenancePolicyUseCaseOutput) -> AppliedPolicyRef:
    return AppliedPolicyRef(
        policy_id=TableMaintenancePolicyId(applied.policy_id),
        version=applied.version,
        target=policy_target_of(applied.target),
    )


def _priority_of(table: Table, manual_priority: TablePriority | None) -> str:
    """Return the priority a run of ``table`` gets: the manual one when given, else the table's own."""
    return (manual_priority or table.priority).value


def _interval(policy: MaintenancePolicyContent) -> int:
    """Return the schedule interval of ``policy`` in seconds, which the reconciliation waits between checks."""
    return int(policy.on.schedule.every.total_seconds())


def _debounce(policy: MaintenancePolicyContent) -> int | None:
    """Return the catalog commit debounce of ``policy`` in seconds; ``None`` when commits call for no check."""
    commit = policy.on.catalog_commit
    return None if commit is None else int(commit.debounce.total_seconds())


def _partitions_of(
    table: Table, planned: PlannedOperation, observation: TableObservation
) -> tuple[SpecPartitions, ...]:
    """Return the partitions ``planned`` rewrites per spec, or ``()`` for the whole table.

    A selection no maintenance call can name (a transform, type or value a partition filter cannot
    express) compacts the whole table, so the partitions a run records are exactly what its jobs ran with.
    """
    if not planned.partitions:
        return ()
    try:
        return group_partitions_by_spec(observation.specs, planned.partitions)
    except ValueError as exc:
        logger.warning(
            "cannot scope %s of %s to partitions (%s); compacting the whole table",
            planned.operation.value,
            table.name.fully_qualified(),
            exc,
        )
        return ()


_VERDICTS = {
    OperationVerdict.DUE: "due",
    OperationVerdict.WAITING_FOR_WRITES: "waiting_for_writes",
    OperationVerdict.NOT_DUE: "not_needed",
    OperationVerdict.COOLDOWN: "cooling_down",
    OperationVerdict.DISABLED: "off",
    OperationVerdict.NEEDS_ATTENTION: "needs_attention",
}


def _scheduled_checks(assessment: MaintenanceAssessment) -> tuple[PlanTableMaintenanceUseCaseOutput.Check, ...]:
    return tuple(
        PlanTableMaintenanceUseCaseOutput.Check(
            operation=a.operation.value,
            verdict=_VERDICTS[a.verdict],
            measurements=tuple(
                PlanTableMaintenanceUseCaseOutput.Measurement(
                    key=m.key,
                    observed=m.observed,
                    unit=m.unit.value,
                    threshold=m.threshold,
                    comparison=None if m.comparison is None else m.comparison.value,
                    met=m.met,
                )
                for m in a.measurements
            ),
            next_eligible_at=a.next_eligible_at,
        )
        for a in assessment.operations
    )


def _manual_checks(requested: list[MaintenanceOperation]) -> tuple[PlanTableMaintenanceUseCaseOutput.Check, ...]:
    return tuple(
        PlanTableMaintenanceUseCaseOutput.Check(
            operation=op.value,
            verdict="due" if op in requested else "not_checked",
            measurements=(),
            next_eligible_at=None,
        )
        for op in MaintenanceOperation.ordered()
    )


def _skip(
    reason: str,
    applied: ResolveApplicableTableMaintenancePolicyUseCaseOutput,
    policy: MaintenancePolicyContent,
    table: Table,
    manual_priority: TablePriority | None,
) -> PlanTableMaintenanceUseCaseOutput:
    return PlanTableMaintenanceUseCaseOutput(
        status="skip",
        reason=reason,
        schedule_interval_seconds=_interval(policy),
        catalog_commit_debounce_seconds=_debounce(policy),
        table_name=table.name.fully_qualified(),
        operations=(),
        policy_id=applied.policy_id,
        policy_name=applied.policy_name,
        policy_version=applied.version,
        policy_target=applied.target,
        priority=_priority_of(table, manual_priority),
    )


def _skip_unknown_table() -> PlanTableMaintenanceUseCaseOutput:
    """Skip a table maintenance does not know; no policy applies, so its triggers are the platform default's."""
    default = MaintenancePolicyContent.platform_default()
    return PlanTableMaintenanceUseCaseOutput(
        status="skip",
        reason="dropped",
        schedule_interval_seconds=_interval(default),
        catalog_commit_debounce_seconds=_debounce(default),
        table_name=None,
        operations=(),
        table_found=False,
    )
