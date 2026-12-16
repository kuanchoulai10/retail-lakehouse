"""Test reconcile_table: one pass over a table decides its assessments, drifted partitions and maintenance plan."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from context.table_maintenance.application.domain.model.shared import (
    AssessmentReason,
    DriftedPartition,
    PartitionFieldInfo,
    PartitionSpecInfo,
    PartitionStats,
    PolicyTarget,
    PolicyTargetType,
    TableId,
    TableMaintenancePolicyId,
    TableObservation,
    TableReconciliationId,
)
from context.table_maintenance.application.domain.model.shared import (
    MaintenanceOperation as Op,
)
from context.table_maintenance.application.domain.model.table import (
    OperationCooldowns,
    PartitionSelectionSettings,
    Table,
    TableName,
)
from context.table_maintenance.application.domain.model.table_maintenance_policy import (
    CompactionUnit,
    MaintenancePolicyContent,
    TableMaintenancePolicyName,
)
from context.table_maintenance.application.domain.model.table_reconciliation import (
    PlanStart,
    ReconciliationOutcome,
    WakeReason,
)
from context.table_maintenance.application.domain.service.table_reconciliation import reconcile_table
from tests.context.table_maintenance.discovery_decision_samples import MANAGED

NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)
UUID = "u-1"
REC = TableReconciliationId("rc-00000000000000000000000001")
NIGHTLY = TableMaintenancePolicyId("mp-00000000000000000000000004")
NIGHTLY_NAME = TableMaintenancePolicyName(value="nightly")
TARGET = PolicyTarget(type=PolicyTargetType.NAMESPACE, path=("iceberg", "sales"))
DEFAULT = MaintenancePolicyContent.platform_default()
DRY_RUN = DEFAULT.with_changes(dry_run=True)
DAY_SPEC = PartitionSpecInfo(
    spec_id=0,
    fields=(PartitionFieldInfo(field_id=1000, name="d", source_column="ts", source_type="timestamp", transform="day"),),
)
EARLIER = DriftedPartition(spec_id=0, values=(1,), since=NOW - timedelta(hours=2))


def table() -> Table:
    """Build a managed table."""
    return Table.register(TableId(UUID), TableName(catalog="iceberg", namespace="sales", table="orders"), MANAGED, NOW)


def part(reducible: int, value: int) -> PartitionStats:
    """Build the stats of one partition of the day spec with ``reducible`` small files."""
    return PartitionStats(
        spec_id=0,
        values=(value,),
        data_file_count=reducible,
        position_delete_file_count=0,
        equality_delete_file_count=0,
        total_data_file_size_bytes=0,
    )


def obs(*partitions: PartitionStats, table_uuid: str = UUID) -> TableObservation:
    """Build an observation of the table holding ``partitions``."""
    return TableObservation(
        table_uuid=table_uuid,
        properties={},
        current_snapshot_id=None,
        specs=(DAY_SPEC,),
        partitions=partitions,
        manifests=(),
        snapshots=(),
    )


def reconcile(
    t: Table,
    *,
    policy: MaintenancePolicyContent = DEFAULT,
    observation: TableObservation | None = None,
    manual: list[Op] | None = None,
    previous_drifted: tuple[DriftedPartition, ...] = (EARLIER,),
    wake_reasons: dict[WakeReason, int] | None = None,
):
    """Reconcile ``t`` under ``policy`` with the platform's cooldowns and partition selection."""
    return reconcile_table(
        reconciliation_id=REC,
        table_uuid=TableId(UUID),
        state=t.maintenance_state(),
        policy=policy,
        policy_id=NIGHTLY,
        policy_name=NIGHTLY_NAME,
        policy_version=3,
        policy_target=TARGET,
        observation=observation,
        wake_reasons=wake_reasons or {WakeReason.SCHEDULE: 1},
        manual=manual,
        previous_drifted=previous_drifted,
        now=NOW,
        cooldowns=OperationCooldowns.platform_default(),
        partition_selection=PartitionSelectionSettings.platform_default(),
    )


def reasons(reconciled) -> dict[Op, AssessmentReason]:
    """Return the reason of each assessment of the reconciliation."""
    return {a.operation: a.reason for a in reconciled.reconciliation.assessments}


def assert_skipped(reconciled, reason: str) -> None:
    """Assert a skip: no assessment, nothing to start, the drifted partitions carried over."""
    r = reconciled.reconciliation
    assert (r.outcome, r.skip_reason, r.assessments) == (ReconciliationOutcome.SKIPPED, reason, ())
    assert (r.plan_start, reconciled.plan.is_empty) == (PlanStart.NOTHING_TO_START, True)
    assert r.drifted_partitions == (EARLIER,)


def test_a_dropped_table_is_skipped_as_dropped():
    """A dropped table is skipped as dropped, whatever the catalog shows."""
    t = table()
    t.mark_dropped(NOW)
    assert_skipped(reconcile(t, observation=obs(part(9, 1))), "dropped")


def test_an_undecided_table_is_skipped_as_unmanaged():
    """An undecided table is skipped as unmanaged."""
    t = Table.register_undecided(TableId(UUID), TableName(catalog="iceberg", namespace="sales", table="orders"), NOW)
    assert_skipped(reconcile(t, observation=obs(part(9, 1))), "unmanaged")


def test_a_missing_observation_is_skipped_as_not_found():
    """A managed table the catalog no longer holds is skipped as not found."""
    assert_skipped(reconcile(table(), observation=None), "not_found")


def test_an_observation_of_another_uuid_is_skipped_as_not_found():
    """A table name now held by another table (another uuid) is skipped as not found."""
    assert_skipped(reconcile(table(), observation=obs(part(9, 1), table_uuid="u-2")), "not_found")


def test_a_scheduled_pass_assesses_every_operation_and_plans_the_due_ones():
    """A scheduled pass assesses each operation, tracks the drifted partitions and plans the due operations."""
    t = table()
    t.record_operation_result(Op.EXPIRE_SNAPSHOTS, False, NOW - timedelta(minutes=1))
    reconciled = reconcile(t, observation=obs(part(9, 1), part(1, 2), part(9, 3)))
    assert reasons(reconciled) == {
        Op.REWRITE_DATA_FILES: AssessmentReason.DRIFTED,
        Op.REWRITE_MANIFESTS: AssessmentReason.AT_DESIRED_STATE,
        Op.EXPIRE_SNAPSHOTS: AssessmentReason.AT_DESIRED_STATE,
        Op.REMOVE_ORPHAN_FILES: AssessmentReason.RUN_COOLDOWN_ELAPSED,
    }
    expire = next(a for a in reconciled.reconciliation.assessments if a.operation == Op.EXPIRE_SNAPSHOTS)
    assert (expire.last_run_at, expire.consecutive_failures) == (NOW - timedelta(minutes=1), 1)
    compaction = reconciled.reconciliation.assessments[0]
    assert [m.key for m in compaction.measurements][:2] == ["reducible_files", "target_file_size"]
    assert [p.operation for p in reconciled.plan.operations] == [Op.REWRITE_DATA_FILES, Op.REMOVE_ORPHAN_FILES]
    assert reconciled.plan.operations[0].partitions == (part(9, 1), part(9, 3))
    assert reconciled.reconciliation.drifted_partitions == (
        EARLIER,
        DriftedPartition(spec_id=0, values=(3,), since=NOW),
    )
    assert reconciled.reconciliation.plan_operations() == (Op.REWRITE_DATA_FILES, Op.REMOVE_ORPHAN_FILES)


def test_a_dry_run_assesses_but_has_nothing_to_start():
    """A dry run makes the same assessments and tracks the partitions, but its plan is empty."""
    reconciled = reconcile(table(), policy=DRY_RUN, observation=obs(part(9, 1)))
    assert reasons(reconciled)[Op.REWRITE_DATA_FILES] == AssessmentReason.DRIFTED
    assert (reconciled.plan.is_empty, reconciled.reconciliation.dry_run) == (True, True)
    assert reconciled.reconciliation.plan_start == PlanStart.NOTHING_TO_START
    assert reconciled.reconciliation.drifted_partitions == (EARLIER,)


def test_a_manual_run_plans_the_requested_operations_and_the_rest_are_not_requested():
    """A manual run plans what it requested on the whole table, measures nothing and carries the drifted partitions."""
    reconciled = reconcile(table(), observation=obs(part(9, 1), part(9, 3)), manual=[Op.EXPIRE_SNAPSHOTS])
    assert reasons(reconciled) == {
        Op.REWRITE_DATA_FILES: AssessmentReason.NOT_REQUESTED,
        Op.REWRITE_MANIFESTS: AssessmentReason.NOT_REQUESTED,
        Op.EXPIRE_SNAPSHOTS: AssessmentReason.MANUALLY_REQUESTED,
        Op.REMOVE_ORPHAN_FILES: AssessmentReason.NOT_REQUESTED,
    }
    assert [(p.operation, p.partitions) for p in reconciled.plan.operations] == [(Op.EXPIRE_SNAPSHOTS, ())]
    assert reconciled.reconciliation.drifted_partitions == (EARLIER,)


def test_a_manual_run_under_a_dry_run_policy_still_plans():
    """A manual run plans its requested operations under a dry-run policy too; the record keeps the dry run."""
    reconciled = reconcile(table(), policy=DRY_RUN, observation=obs(), manual=[Op.REWRITE_MANIFESTS])
    assert [p.operation for p in reconciled.plan.operations] == [Op.REWRITE_MANIFESTS]
    assert (reconciled.reconciliation.dry_run, reconciled.reconciliation.plan_start) == (True, PlanStart.PENDING)


def test_a_pass_with_a_plan_is_pending():
    """A pass whose plan holds an operation waits for its start; one with nothing due has nothing to start."""
    due = reconcile(table(), observation=obs(part(9, 1)))
    quiet = reconcile(table(), policy=DEFAULT.with_changes(remove_orphan_files=None), observation=obs())
    assert (due.reconciliation.outcome, due.reconciliation.plan_start) == (
        ReconciliationOutcome.PLANNED,
        PlanStart.PENDING,
    )
    assert (quiet.plan.is_empty, quiet.reconciliation.plan_start) == (True, PlanStart.NOTHING_TO_START)
    assert quiet.reconciliation.drifted_partitions == ()


def test_the_reconciliation_keeps_the_wake_reasons_and_policy():
    """The reconciliation is the given id, of the table, at ``now``, with its wake reasons and the applied policy."""
    wake = {WakeReason.CATALOG_COMMIT: 3, WakeReason.SCHEDULE: 1}
    r = reconcile(table(), observation=obs(), wake_reasons=wake).reconciliation
    assert (r.id, r.table_uuid, r.reconciled_at, dict(r.wake_reasons)) == (REC, TableId(UUID), NOW, wake)
    assert (r.policy_id, r.policy_name, r.policy_version, r.policy_target) == (NIGHTLY, NIGHTLY_NAME, 3, TARGET)
    assert r.run_ids == {}


def per_table_policy() -> MaintenancePolicyContent:
    """Return the default policy with its compaction measured per table."""
    spec = DEFAULT.rewrite_data_files
    assert spec is not None
    return DEFAULT.with_changes(
        rewrite_data_files=spec.with_changes(target=spec.target.with_changes(per=CompactionUnit.TABLE))
    )


def test_a_per_partition_pass_tracks_the_drifted_partitions_from_the_previous_ones():
    """A partition still drifted keeps its since, a new one gets now, a gone one is dropped."""
    gone = DriftedPartition(spec_id=0, values=(2,), since=NOW - timedelta(hours=1))
    reconciled = reconcile(
        table(), observation=obs(part(9, 1), part(9, 3), part(1, 2)), previous_drifted=(EARLIER, gone)
    )
    assert reconciled.reconciliation.drifted_partitions == (
        EARLIER,
        DriftedPartition(spec_id=0, values=(3,), since=NOW),
    )


def test_a_per_table_compaction_pass_has_no_drifted_partitions():
    """A compaction measured per table tracks no partitions, so the previous ones are not carried."""
    reconciled = reconcile(table(), policy=per_table_policy(), observation=obs(part(9, 1), part(9, 3)))
    assert reasons(reconciled)[Op.REWRITE_DATA_FILES] == AssessmentReason.DRIFTED
    assert reconciled.reconciliation.drifted_partitions == ()


def test_a_policy_without_compaction_has_no_drifted_partitions():
    """A policy with no compaction block tracks no partitions."""
    reconciled = reconcile(table(), policy=DEFAULT.with_changes(rewrite_data_files=None), observation=obs(part(9, 1)))
    assert reconciled.reconciliation.drifted_partitions == ()


def test_a_manual_run_carries_the_previous_drifted_partitions():
    """A manual run measures nothing and copies the previous drifted partitions."""
    reconciled = reconcile(table(), observation=obs(part(1, 5)), manual=[Op.REWRITE_DATA_FILES])
    assert reconciled.reconciliation.drifted_partitions == (EARLIER,)


def test_a_skip_carries_the_previous_drifted_partitions():
    """A skipped pass copies the previous drifted partitions."""
    t = table()
    t.mark_dropped(NOW)
    assert reconcile(t, observation=None).reconciliation.drifted_partitions == (EARLIER,)


def test_a_held_compaction_still_tracks_its_drifted_partitions():
    """A compaction held by its cooldown is still measured, and its drifted partitions tracked."""
    t = table()
    t.record_operation_result(Op.REWRITE_DATA_FILES, False, NOW - timedelta(seconds=1))
    reconciled = reconcile(t, observation=obs(part(9, 1), part(9, 3)))
    assert reasons(reconciled)[Op.REWRITE_DATA_FILES] == AssessmentReason.IN_FAILURE_BACKOFF
    assert reconciled.reconciliation.drifted_partitions == (
        EARLIER,
        DriftedPartition(spec_id=0, values=(3,), since=NOW),
    )
