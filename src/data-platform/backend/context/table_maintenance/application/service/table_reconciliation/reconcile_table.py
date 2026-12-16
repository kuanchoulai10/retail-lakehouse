"""Define the ReconcileTableService."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING

from context.table_maintenance.application.domain.model.shared import (
    MaintenanceOperation,
    PlannedOperation,
    TableId,
    TableMaintenancePolicyId,
    TablePriority,
    TableReconciliationId,
)
from context.table_maintenance.application.domain.model.table import (
    DEFAULT_OPERATION_COOLDOWNS,
    DEFAULT_PARTITION_SELECTION_SETTINGS,
    AppliedPolicyRef,
)
from context.table_maintenance.application.domain.model.table_maintenance_policy import (
    MaintenancePolicyContent,
    TableMaintenancePolicyName,
)
from context.table_maintenance.application.domain.model.table_reconciliation import WakeReason
from context.table_maintenance.application.domain.service.table import (
    group_partitions_by_spec,
    measure_table,
)
from context.table_maintenance.application.domain.service.table_maintenance_run import build_maintenance_job_content
from context.table_maintenance.application.domain.service.table_reconciliation import reconcile_table
from context.table_maintenance.application.exceptions import ValidationError
from context.table_maintenance.application.port.inbound.table_maintenance_policy import (
    ResolveApplicableTableMaintenancePolicyUseCase,
    ResolveApplicableTableMaintenancePolicyUseCaseInput,
    ResolveApplicableTableMaintenancePolicyUseCaseOutput,
)
from context.table_maintenance.application.port.inbound.table_reconciliation import (
    ReconcileTableUseCase,
    ReconcileTableUseCaseInput,
    ReconcileTableUseCaseOutput,
)
from context.table_maintenance.application.port.outbound.table import TableMetadataRef
from context.table_maintenance.application.service.shared import policy_target_of, translate_domain_errors

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime

    from context.table_maintenance.application.domain.model.shared import (
        MaintenancePlan,
        SpecPartitions,
        TableObservation,
    )
    from context.table_maintenance.application.domain.model.table import (
        OperationCooldowns,
        PartitionSelectionSettings,
        Table,
    )
    from context.table_maintenance.application.domain.model.table_reconciliation import TableReconciliation
    from context.table_maintenance.application.port.outbound.table import (
        ReadTableMetadataGateway,
        TableMetricsStore,
        TablesRepo,
    )
    from context.table_maintenance.application.port.outbound.table_reconciliation import (
        TableReconciliationsRepo,
    )

logger = logging.getLogger(__name__)

_DEFAULT_RETENTION = timedelta(days=1)


class ReconcileTableService(ReconcileTableUseCase):
    """Reconcile a table once: decide its maintenance plan in the domain and save the reconciliation."""

    def __init__(  # noqa: PLR0913
        self,
        tables_repo: TablesRepo,
        catalog_gateway: ReadTableMetadataGateway,
        resolve_applicable_policy: ResolveApplicableTableMaintenancePolicyUseCase,
        reconciliations_repo: TableReconciliationsRepo,
        *,
        metrics_store: TableMetricsStore,
        cooldowns: OperationCooldowns = DEFAULT_OPERATION_COOLDOWNS,
        partition_selection: PartitionSelectionSettings = DEFAULT_PARTITION_SELECTION_SETTINGS,
        retention: timedelta = _DEFAULT_RETENTION,
    ) -> None:
        """Bind the repos, the catalog gateway, the applicable policy resolution and the metrics store.

        ``cooldowns`` are the platform's cooldown of each operation and the cap where the doubling
        of a failing operation's cooldown stops. ``partition_selection`` is how many partitions a
        compaction job takes and how long a partition waits after a write. ``retention`` is how long a
        table's reconciliations are kept; each save deletes the older ones, the latest never.
        """
        self._tables_repo = tables_repo
        self._catalog_gateway = catalog_gateway
        self._resolve_applicable_policy = resolve_applicable_policy
        self._reconciliations_repo = reconciliations_repo
        self._metrics_store = metrics_store
        self._cooldowns = cooldowns
        self._partition_selection = partition_selection
        self._retention = retention

    def execute(self, request: ReconcileTableUseCaseInput) -> ReconcileTableUseCaseOutput:
        """Reconcile the table, save the reconciliation and return its maintenance plan.

        ``now`` comes from the caller so that a workflow can supply a deterministic time. A table
        maintenance does not know is skipped as dropped and never recorded. Every other pass resolves
        the policy that applies, observes the table unless it is dropped, unmanaged or undecided, and
        lets ``reconcile_table`` decide: a skip (dropped, unmanaged, or not found in the catalog under
        its uuid), or one assessment per operation and the maintenance plan. The reconciliation is
        saved under the request's id, replacing one a retry saved before while its plan start is
        ``pending`` or ``nothing_to_start``, and then the table's reconciliations older than the
        retention are deleted, its latest kept; a failed delete is logged and the pass stands.

        A pass that observes the table first lifts the needs-attention marks set under an earlier
        applicable policy and saves the table, with its version checked, only when it lifted any (a
        concurrent change raises ``ConcurrentUpdateError``, and the caller retries); then it writes
        the newest commit alone, when that moves the last commit, and saves the table's metrics. A
        skip forgets the metrics. The drifted partitions the pass starts from are those of the table's
        latest reconciliation, none when it has none, and the saved reconciliation holds the ones it found.

        Every planned operation starts at the size the table remembers for it, and a due compaction
        rewrites with the policy's rewrite options: the selected partitions with their ``where``
        clauses on a scheduled pass with ``per: partition``, else the whole table.
        """
        manual = self._parse_manual(request.manual_operations)
        manual_priority = self._parse_manual_priority(request.manual_priority)
        with translate_domain_errors():
            reconciliation_id = TableReconciliationId(request.reconciliation_id)
            wake_reasons = _wake_reasons(request.wake_reasons)
        table = self._tables_repo.get(TableId(request.table_uuid))
        if table is None:
            self._forget_metrics(request.table_uuid)
            return _skip_unknown_table()
        applied = self._resolve(table)
        policy = MaintenancePolicyContent.from_primitives(applied.content)
        observation = None
        if table.maintenance_state().skip_reason() is None:
            ref = TableMetadataRef(table.name.catalog, table.name.namespace, table.name.table)
            observation = self._catalog_gateway.observe_table(ref)
        with translate_domain_errors():
            if observation is not None and observation.table_uuid == table.id.value:
                self._lift_stale_marks(table, applied, request.now)
                self._record_last_commit(table, observation.last_committed_at)
                self._save_metrics(table, observation, request.now)
            else:
                self._forget_metrics(request.table_uuid)
            previous = self._reconciliations_repo.latest_for(table.id)
            reconciled = reconcile_table(
                reconciliation_id=reconciliation_id,
                table_uuid=table.id,
                state=table.maintenance_state(),
                policy=policy,
                policy_id=TableMaintenancePolicyId(applied.policy_id),
                policy_name=TableMaintenancePolicyName(value=applied.policy_name),
                policy_version=applied.version,
                policy_target=policy_target_of(applied.target),
                observation=observation,
                wake_reasons=wake_reasons,
                manual=manual,
                previous_drifted=previous.drifted_partitions if previous is not None else (),
                now=request.now,
                cooldowns=self._cooldowns,
                partition_selection=self._partition_selection,
            )
            self._reconciliations_repo.save(reconciled.reconciliation)
            self._purge_expired(table.id, request.now)
            return self._render(
                table,
                applied,
                policy,
                reconciled.reconciliation,
                reconciled.plan,
                observation,
                request,
                manual_priority,
            )

    def _lift_stale_marks(
        self, table: Table, applied: ResolveApplicableTableMaintenancePolicyUseCaseOutput, now: datetime
    ) -> None:
        """Lift the marks set under another policy than ``applied`` and save the table, only when any was lifted.

        The table is saved from the copy read, with its version checked: a change landed since the
        read raises ``ConcurrentUpdateError`` and the whole reconcile is retried. A pass that lifts
        nothing never moves the table's version, so it refuses no concurrent attach or priority change.
        """
        if table.lift_attention_set_under_another_policy(_applied_policy_ref_of(applied), now):
            self._tables_repo.update(table)

    def _record_last_commit(self, table: Table, at: datetime | None) -> None:
        """Write the newest commit the observation saw, when it is newer than the table read.

        Only the last commit is written, and the store applies the same rule again, so a rename,
        unmanage, drop or recorded result landed during the catalog read is never put back.
        """
        if at is not None and table.record_last_commit(at):
            self._tables_repo.record_last_commit(table.id, at)

    def _purge_expired(self, table_id: TableId, now: datetime) -> None:
        """Delete the table's reconciliations older than the retention; a failure is logged and nothing more.

        The pass is already saved, so housekeeping that fails neither fails nor retries it; an
        expired reconciliation left behind goes with the table's next pass.
        """
        try:
            self._reconciliations_repo.delete_expired(table_id, now - self._retention)
        except Exception as exc:
            logger.warning("could not delete the expired reconciliations of table %s: %s", table_id.value, exc)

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

    def _render(  # noqa: PLR0913
        self,
        table: Table,
        applied: ResolveApplicableTableMaintenancePolicyUseCaseOutput,
        policy: MaintenancePolicyContent,
        reconciliation: TableReconciliation,
        plan: MaintenancePlan,
        observation: TableObservation | None,
        request: ReconcileTableUseCaseInput,
        manual_priority: TablePriority | None,
    ) -> ReconcileTableUseCaseOutput:
        operations = ()
        if observation is not None:
            operations = tuple(
                ReconcileTableUseCaseOutput.Operation(
                    operation=planned.operation.value,
                    content=build_maintenance_job_content(
                        planned.operation,
                        policy,
                        observation.properties,
                        request.now,
                        _partitions_of(table, planned, observation),
                    ).to_primitives(),
                    start_size=table.operation_state(planned.operation).start_size().value,
                )
                for planned in plan.operations
            )
        return ReconcileTableUseCaseOutput(
            recorded=True,
            status="planned" if reconciliation.skip_reason is None else "skip",
            reason=reconciliation.skip_reason,
            schedule_interval_seconds=_interval(policy),
            catalog_commit_debounce_seconds=_debounce(policy),
            table_name=table.name.fully_qualified(),
            operations=operations,
            dry_run=policy.dry_run,
            policy_id=applied.policy_id,
            policy_name=applied.policy_name,
            policy_version=applied.version,
            policy_target=applied.target,
            priority=(manual_priority or table.priority).value,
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


def _wake_reasons(raw: Mapping[str, int]) -> dict[WakeReason, int]:
    try:
        return {WakeReason(reason): count for reason, count in raw.items()}
    except ValueError as exc:
        raise ValidationError(f"unknown wake reason: {exc}") from exc


def _applied_policy_ref_of(applied: ResolveApplicableTableMaintenancePolicyUseCaseOutput) -> AppliedPolicyRef:
    return AppliedPolicyRef(
        policy_id=TableMaintenancePolicyId(applied.policy_id),
        version=applied.version,
        target=policy_target_of(applied.target),
    )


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


def _skip_unknown_table() -> ReconcileTableUseCaseOutput:
    """Skip a table maintenance does not know, unrecorded; no policy applies, so its triggers are the default's."""
    default = MaintenancePolicyContent.platform_default()
    return ReconcileTableUseCaseOutput(
        recorded=False,
        status="skip",
        reason="dropped",
        schedule_interval_seconds=_interval(default),
        catalog_commit_debounce_seconds=_debounce(default),
        table_name=None,
        operations=(),
        table_found=False,
    )
