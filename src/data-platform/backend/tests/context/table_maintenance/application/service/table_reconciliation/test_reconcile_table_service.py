"""Test the ReconcileTableService: one reconciliation of a table decides its plan and saves the reconciliation."""

from __future__ import annotations

import copy
import itertools
from datetime import timedelta
from typing import Any

import pytest

from context.table_maintenance.application.domain.model.shared import (
    ComputeSize,
    DriftedPartition,
    MaintenanceOperation,
    ManifestStats,
    PartitionFieldInfo,
    PartitionSpecInfo,
    PartitionStats,
    PolicyTarget,
    PolicyTargetType,
    SnapshotInfo,
    TableId,
    TableMaintenancePolicyId,
    TableObservation,
    TablePriority,
)
from context.table_maintenance.application.domain.model.table import (
    AppliedPolicyRef,
    AttentionMark,
    OperationCooldowns,
    PartitionSelectionSettings,
    Table,
    TableMetrics,
    TableName,
    TableStatus,
)
from context.table_maintenance.application.domain.model.table_maintenance_policy import (
    DEFAULT_POLICY_ID,
    DEFAULT_POLICY_NAME,
    AtMost,
    CatalogCommitTrigger,
    CompactionUnit,
    MaintenancePolicyContent,
    RewriteDataFilesSpec,
    RewriteDataFilesTarget,
    ScheduleTrigger,
    TableMaintenancePolicyName,
)
from context.table_maintenance.application.domain.model.table_reconciliation import PlanStart, ReconciliationOutcome
from context.table_maintenance.application.exceptions import ConcurrentUpdateError, ValidationError
from context.table_maintenance.application.port.inbound.table_maintenance_policy import (
    AttachTableMaintenancePolicyUseCaseInput,
    CreateTableMaintenancePolicyUseCaseInput,
    DetachTableMaintenancePolicyUseCaseInput,
    UpdateTableMaintenancePolicyUseCaseInput,
)
from context.table_maintenance.application.port.inbound.table_reconciliation import (
    ReconcileTableUseCaseInput,
    ReconcileTableUseCaseOutput,
)
from context.table_maintenance.application.service.table_maintenance_policy import (
    AttachTableMaintenancePolicyService,
    CreateTableMaintenancePolicyService,
    DetachTableMaintenancePolicyService,
    UpdateTableMaintenancePolicyService,
)
from context.table_maintenance.application.service.table_reconciliation import ReconcileTableService
from tests.context.table_maintenance.discovery_decision_samples import MANAGED, UNMANAGED
from tests.context.table_maintenance.fakes.in_memory_catalogs_repo import InMemoryCatalogsRepo
from tests.context.table_maintenance.fakes.in_memory_namespaces_repo import InMemoryNamespacesRepo
from tests.context.table_maintenance.fakes.in_memory_table_reconciliations_repo import (
    InMemoryTableReconciliationsRepo,
)
from tests.context.table_maintenance.fakes.in_memory_tables_repo import InMemoryTablesRepo
from tests.context.table_maintenance.fakes.policy_with_only_operation import policy_with_only_operation
from tests.context.table_maintenance.fakes.policy_with_operation import policy_with_operation
from tests.context.table_maintenance.fakes.reconcile_service_on_fakes import reconcile_service_on_fakes
from tests.context.table_maintenance.fakes.recording_send_table_change_gateway import (
    RecordingSendTableChangeGateway,
)
from tests.context.table_maintenance.fakes.saved_reconciliation import saved_reconciliation
from tests.context.table_maintenance.fakes.track_calls import track_calls

_IDS = (f"rc-{n:026d}" for n in itertools.count(1))

NAME = TableName(catalog="iceberg", namespace="sales", table="orders")
KEY = ("iceberg", "sales", "orders")
OPS = MaintenanceOperation
DEFAULT = MaintenancePolicyContent.platform_default()


def _every(content: MaintenancePolicyContent, interval: timedelta) -> MaintenancePolicyContent:
    """Return ``content`` checked on a schedule of ``interval``."""
    return content.with_changes(on=content.on.with_changes(schedule=ScheduleTrigger(every=interval)))


def _table(repo, now, uuid="u-1", name=NAME):
    table = Table.register(TableId(uuid), name, MANAGED, now)
    repo.create(table)
    return table


def _partition(spec_id, values, files=10, size=10 * 1024, written=None):
    return PartitionStats(
        spec_id=spec_id,
        values=tuple(values),
        data_file_count=files,
        position_delete_file_count=0,
        equality_delete_file_count=0,
        total_data_file_size_bytes=size,
        last_written_at=written,
    )


def _selected(operation) -> list[tuple[int, list[list[object]]]]:
    """Return each partition spec a planned compaction rewrites and its partitions' values."""
    return [(p["spec"]["spec_id"], p["values"]) for p in operation.content.get("partitions", [])]


def _field(name):
    return PartitionFieldInfo(field_id=1000, name=name, source_column=name, source_type="string", transform="identity")


def _spec(spec_id, *fields):
    return PartitionSpecInfo(spec_id=spec_id, fields=fields)


def _observation(  # noqa: PLR0913
    *,
    table_uuid: str,
    properties: dict[str, str] | None = None,
    current_snapshot_id: int | None = None,
    specs=(),
    partitions=(),
    manifests=(),
    snapshots=(),
) -> TableObservation:
    """Return the catalog's observation of a table, the parts it is not given empty."""
    return TableObservation(
        table_uuid=table_uuid,
        properties={} if properties is None else properties,
        current_snapshot_id=current_snapshot_id,
        specs=tuple(specs),
        partitions=tuple(partitions),
        manifests=tuple(manifests),
        snapshots=tuple(snapshots),
    )


def _observe(catalog, now, **overrides):
    fields: dict[str, Any] = {
        "table_uuid": "u-1",
        "current_snapshot_id": 12,
        "specs": [_spec(0, _field("region")), _spec(1, _field("country"))],
        "partitions": [_partition(0, ["eu"]), _partition(1, ["de"])],
        "manifests": [ManifestStats(length_bytes=100)] * 6,
        "snapshots": [
            SnapshotInfo(snapshot_id=i, committed_at=now - timedelta(days=10, minutes=i)) for i in range(1, 13)
        ],
    }
    fields.update(overrides)
    catalog.add_table(*KEY, "u-1")
    catalog.observations[KEY] = _observation(**fields)


@pytest.fixture
def policies(policies_repo):
    """Provide the policies repo holding the platform default policy."""
    return policies_repo


@pytest.fixture
def reconciliations():
    """Provide an empty reconciliations repo."""
    return InMemoryTableReconciliationsRepo()


@pytest.fixture
def planner(tables_repo, catalog, resolve_applicable_policy, metrics_store, reconciliations):
    """Provide the reconcile table service on the fakes."""
    return reconcile_service_on_fakes(
        tables_repo, catalog, resolve_applicable_policy, metrics_store, reconciliations_repo=reconciliations
    )


def _use_policy(policies, now, content):
    """Replace the default policy's content, so it applies to every table."""
    UpdateTableMaintenancePolicyService(
        policies,
        InMemoryCatalogsRepo(),
        InMemoryNamespacesRepo(),
        InMemoryTablesRepo(),
        RecordingSendTableChangeGateway(),
        clock=lambda: now,
    ).execute(
        UpdateTableMaintenancePolicyUseCaseInput(name=DEFAULT_POLICY_NAME, content=content.to_primitives(), version=1)
    )


def _plan(planner, now, manual=None, uuid="u-1", manual_priority=None, reconciliation_id=None):
    """Reconcile the table once, under a new reconciliation id unless one is given."""
    operations = None if manual is None else tuple(manual)
    return planner.execute(
        ReconcileTableUseCaseInput(
            reconciliation_id=next(_IDS) if reconciliation_id is None else reconciliation_id,
            table_uuid=uuid,
            now=now,
            wake_reasons={"manual_run" if manual is not None else "schedule": 1},
            manual_operations=operations,
            manual_priority=manual_priority,
        )
    )


# --- plan ---


def test_plan_carries_the_tables_priority(planner, tables_repo, catalog, now):
    """A plan names the priority the table has, P3 when it was never set."""
    table = _table(tables_repo, now)
    _observe(catalog, now)
    assert _plan(planner, now).priority == "P3"
    table.set_priority(TablePriority.P1, now)
    tables_repo.update(table)
    assert _plan(planner, now).priority == "P1"
    assert _plan(planner, now, ["rewrite_manifests"]).priority == "P1"


def test_plan_takes_the_manual_priority_over_the_tables(planner, tables_repo, catalog, now):
    """A plan with a manual priority names it, and the table keeps its own."""
    table = _table(tables_repo, now)
    table.set_priority(TablePriority.P1, now)
    tables_repo.update(table)
    _observe(catalog, now)
    assert _plan(planner, now, ["rewrite_manifests"], manual_priority="P0").priority == "P0"
    assert tables_repo.items["u-1"].priority is TablePriority.P1


def test_plan_rejects_an_unknown_manual_priority(planner, tables_repo, catalog, now):
    """A manual priority that is not P0 to P3 is rejected."""
    _table(tables_repo, now)
    _observe(catalog, now)
    with pytest.raises(ValidationError):
        _plan(planner, now, ["rewrite_manifests"], manual_priority="P5")


def test_skipped_plans_carry_a_priority_too(planner, tables_repo, catalog, now):
    """A skip plan names the table's priority, and P3 when the table is unknown."""
    unmanaged = _table(tables_repo, now, uuid="u-u", name=TableName(catalog="c", namespace="n", table="u"))
    unmanaged.set_priority(TablePriority.P2, now)
    unmanaged.unmanage(UNMANAGED.decided_by, now)
    tables_repo.update(unmanaged)
    assert _plan(planner, now, uuid="u-u").priority == "P2"
    assert _plan(planner, now, uuid="missing").priority == "P3"


def test_plan_skip_reasons(planner, tables_repo, catalog, now):
    """Each table that cannot be planned is skipped with the reason for it."""
    assert _plan(planner, now, uuid="missing").reason == "dropped"
    dropped = _table(tables_repo, now, uuid="u-d", name=TableName(catalog="c", namespace="n", table="d"))
    dropped.mark_dropped(now)
    unmanaged = _table(tables_repo, now, uuid="u-u", name=TableName(catalog="c", namespace="n", table="u"))
    unmanaged.unmanage(UNMANAGED.decided_by, now)
    gone = _table(tables_repo, now)
    results = {uuid: _plan(planner, now, uuid=uuid) for uuid in ("u-d", "u-u", gone.id.value)}
    assert {k: (v.status, v.reason) for k, v in results.items()} == {
        "u-d": ("skip", "dropped"),
        "u-u": ("skip", "unmanaged"),
        "u-1": ("skip", "not_found"),
    }
    assert all(v.operations == () for v in results.values())
    assert results["u-1"].schedule_interval_seconds == 3600


def test_plan_carries_the_fully_qualified_table_name(planner, tables_repo, catalog, now):
    """The plan carries the fully qualified table name."""
    _table(tables_repo, now)
    _observe(catalog, now)
    assert _plan(planner, now).table_name == "iceberg.sales.orders"


def test_plan_skip_carries_the_table_name_when_the_table_is_known(planner, tables_repo, catalog, now):
    """A skipped plan carries the table name when the table is known and None otherwise."""
    unmanaged = _table(tables_repo, now, uuid="u-u", name=TableName(catalog="c", namespace="n", table="u"))
    unmanaged.unmanage(UNMANAGED.decided_by, now)
    assert _plan(planner, now, uuid="u-u").table_name == "c.n.u"
    assert _plan(planner, now, uuid="missing").table_name is None


def _three_regions(catalog, now, size=10 * 1024):
    """Observe a table partitioned by region whose three partitions all need compaction."""
    _observe(
        catalog,
        now,
        specs=[_spec(0, _field("region"))],
        partitions=[_partition(0, [region], size=size) for region in ("eu", "us", "ap")],
    )


def test_due_compaction_targets_the_drifted_partitions(planner, tables_repo, catalog, now):
    """A due compaction rewrites the partitions over the target, with the table's file size and the policy's options."""
    _table(tables_repo, now)
    _observe(
        catalog,
        now,
        specs=[_spec(0, _field("region"))],
        partitions=[_partition(0, ["eu"]), _partition(0, ["us"], files=1), _partition(0, ["o'neil"])],
    )
    compaction = _plan(planner, now).operations[0]
    assert _selected(compaction) == [(0, [["o'neil"], ["eu"]])]
    assert compaction.content["target_file_size_bytes"] == 536870912
    assert compaction.content["options"] == {"min_input_files": 2, "partial_progress_enabled": True}


def test_two_specs_give_two_selections(planner, tables_repo, catalog, now):
    """A selection across two partition specs gives one selection per spec, in spec order."""
    _table(tables_repo, now)
    _observe(catalog, now)
    assert [spec_id for spec_id, _ in _selected(_plan(planner, now).operations[0])] == [0, 1]


def test_the_plan_takes_at_most_the_cap(tables_repo, catalog, resolve_applicable_policy, now):
    """A capped job takes the partitions with the most reducible files."""
    planner = reconcile_service_on_fakes(
        tables_repo,
        catalog,
        resolve_applicable_policy,
        partition_selection=PartitionSelectionSettings.platform_default().with_changes(partitions_per_job=2),
    )
    _table(tables_repo, now)
    _observe(
        catalog,
        now,
        specs=[_spec(0, _field("region"))],
        partitions=[_partition(0, [f"r{i}"], files=6 + i) for i in range(5)],
    )
    assert _selected(_plan(planner, now).operations[0]) == [(0, [["r4"], ["r3"]])]


def test_an_unrenderable_partition_compacts_the_whole_table(planner, tables_repo, catalog, caplog, now):
    """A selected partition whose value no job can name compacts the whole table, with a warning."""
    _table(tables_repo, now)
    day_ns = PartitionFieldInfo(
        field_id=1000, name="d", source_column="ts", source_type="timestamp_ns", transform="day"
    )
    _observe(catalog, now, specs=[_spec(0, day_ns)], partitions=[_partition(0, [19700])])
    compaction = _plan(planner, now).operations[0]
    assert (compaction.operation, _selected(compaction)) == ("rewrite_data_files", [])
    assert "compacting the whole table" in caplog.text


def test_per_table_selects_no_partitions(planner, tables_repo, catalog, policies, now):
    """A compaction per table rewrites the whole table, with no partitions."""
    _use_policy(
        policies,
        now,
        policy_with_operation(
            DEFAULT,
            OPS.REWRITE_DATA_FILES,
            RewriteDataFilesSpec(
                target=RewriteDataFilesTarget(reducible_files=AtMost(at_most=5), per=CompactionUnit.TABLE)
            ),
        ),
    )
    _table(tables_repo, now)
    _three_regions(catalog, now)
    assert _selected(_plan(planner, now).operations[0]) == []


def test_a_manual_compaction_selects_no_partitions(planner, tables_repo, catalog, now):
    """A manual compaction rewrites the whole table."""
    _table(tables_repo, now)
    _three_regions(catalog, now)
    assert _selected(_plan(planner, now, ["rewrite_data_files"]).operations[0]) == []


def test_every_partition_written_now_plans_no_compaction(planner, tables_repo, catalog, now, reconciliations):
    """When every partition over the target was written within the quiet period, no compaction is planned."""
    _table(tables_repo, now)
    _observe(
        catalog,
        now,
        specs=[_spec(0, _field("region"))],
        partitions=[_partition(0, ["eu"], written=now - timedelta(seconds=10))],
    )
    plan = _plan(planner, now)
    assert "rewrite_data_files" not in [o.operation for o in plan.operations]
    check = _checks(reconciliations)["rewrite_data_files"]
    assert (check.reason, check.next_eligible_at) == ("waiting_for_writes", now + timedelta(seconds=110))


def test_the_plan_records_the_drifted_partitions(planner, tables_repo, catalog, reconciliations, now):
    """A scheduled plan saves the drifted partitions on its reconciliation, sorted by repr of values."""
    _table(tables_repo, now)
    _observe(
        catalog,
        now,
        specs=[_spec(0, _field("region"))],
        partitions=[_partition(0, ["eu"]), _partition(0, ["o'neil"])],
    )
    _plan(planner, now)
    assert _latest(reconciliations).drifted_partitions == (
        DriftedPartition(spec_id=0, values=("o'neil",), since=now),
        DriftedPartition(spec_id=0, values=("eu",), since=now),
    )


def test_the_previous_drifted_partitions_come_from_the_latest_reconciliation(
    planner, tables_repo, catalog, reconciliations, now
):
    """A partition still drifted keeps the since the latest reconciliation recorded for it."""
    _table(tables_repo, now)
    _three_regions(catalog, now)
    earlier = now - timedelta(hours=3)
    saved_reconciliation(
        reconciliations,
        table_uuid="u-1",
        reconciled_at=now - timedelta(minutes=5),
        drifted_partitions=(DriftedPartition(spec_id=0, values=("eu",), since=earlier),),
    )
    _plan(planner, now)
    assert {p.values: p.since for p in _latest(reconciliations).drifted_partitions} == {
        ("eu",): earlier,
        ("us",): now,
        ("ap",): now,
    }


def test_the_since_of_a_drifted_partition_survives_a_reconciliation_older_than_the_retention(
    planner, tables_repo, catalog, reconciliations, now
):
    """A table whose only reconciliation is older than the retention keeps it, so the since survives."""
    _table(tables_repo, now)
    _three_regions(catalog, now)
    long_ago = now - timedelta(days=7)
    saved_reconciliation(
        reconciliations,
        table_uuid="u-1",
        reconciled_at=long_ago,
        drifted_partitions=(DriftedPartition(spec_id=0, values=("eu",), since=long_ago),),
    )
    _plan(planner, now)
    assert {p.values: p.since for p in _latest(reconciliations).drifted_partitions}[("eu",)] == long_ago


def test_a_second_plan_keeps_since(planner, tables_repo, catalog, reconciliations, now):
    """A partition still over the target keeps the time it was first seen."""
    _table(tables_repo, now)
    _three_regions(catalog, now)
    _plan(planner, now)
    _plan(planner, now + timedelta(minutes=10))
    assert {e.since for e in _latest(reconciliations).drifted_partitions} == {now}


def test_a_dry_run_still_records_them(planner, tables_repo, catalog, policies, reconciliations, now):
    """A dry run plans nothing, yet the drifted partitions are saved."""
    _use_policy(policies, now, DEFAULT.with_changes(dry_run=True))
    _table(tables_repo, now)
    _three_regions(catalog, now)
    _plan(planner, now)
    assert len(_latest(reconciliations).drifted_partitions) == 3


def test_a_manual_plan_carries_them(planner, tables_repo, catalog, reconciliations, now):
    """A manual plan assesses nothing and copies the previous reconciliation's drifted partitions."""
    _table(tables_repo, now)
    _three_regions(catalog, now)
    _plan(planner, now)
    scheduled = _latest(reconciliations).drifted_partitions
    _plan(planner, now + timedelta(minutes=1), ["rewrite_data_files"])
    assert (len(scheduled), _latest(reconciliations).drifted_partitions) == (3, scheduled)


def test_a_metrics_failure_still_records_them(
    planner, tables_repo, catalog, metrics_store, reconciliations, monkeypatch, now
):
    """A metrics store that fails does not stop the drifted partitions from being saved."""
    monkeypatch.setattr(metrics_store, "save", _database_down)
    _table(tables_repo, now)
    _three_regions(catalog, now)
    _plan(planner, now)
    assert len(_latest(reconciliations).drifted_partitions) == 3


def test_the_saved_reconciliation_keeps_the_applied_policys_target(
    planner, tables_repo, catalog, policies, catalogs_repo, namespaces_repo, reconciliations, now
):
    """A reconciliation saved under a policy attached to a namespace keeps that place as its policy target."""
    _table(tables_repo, now)
    _observe(catalog, now)
    CreateTableMaintenancePolicyService(policies, clock=lambda: now).execute(
        CreateTableMaintenancePolicyUseCaseInput(name="gold", content=DEFAULT.to_primitives())
    )
    AttachTableMaintenancePolicyService(
        policies,
        catalogs_repo,
        namespaces_repo,
        tables_repo,
        catalog,
        RecordingSendTableChangeGateway(),
        clock=lambda: now,
    ).execute(
        AttachTableMaintenancePolicyUseCaseInput(target_type="namespace", path=("iceberg", "sales"), policy_name="gold")
    )
    _plan(planner, now)
    saved = _latest(reconciliations)
    assert (saved.policy_name.value, saved.policy_target) == (
        "gold",
        PolicyTarget(type=PolicyTargetType.NAMESPACE, path=("iceberg", "sales")),
    )


@pytest.mark.parametrize("skip", ["dropped", "unmanaged"])
def test_a_skipped_plan_carries_them(planner, tables_repo, catalog, reconciliations, skip, now):
    """A skipped plan copies the previous reconciliation's drifted partitions."""
    table = _table(tables_repo, now)
    _three_regions(catalog, now)
    _plan(planner, now)
    previous = _latest(reconciliations).drifted_partitions
    stored = tables_repo.get(table.id)
    if skip == "dropped":
        stored.mark_dropped(now)
    else:
        stored.unmanage(UNMANAGED.decided_by, now)
    tables_repo.update(stored)
    assert _plan(planner, now + timedelta(minutes=1)).status == "skip"
    assert (len(previous), _latest(reconciliations).drifted_partitions) == (3, previous)


def test_a_selected_spec_without_partition_fields_compacts_the_whole_table(planner, tables_repo, catalog, now):
    """Partitions of a spec whose fields are all void beside another spec's compact the whole table."""
    void = _field("old").with_changes(field_id=1001, transform="void")
    _table(tables_repo, now)
    _observe(
        catalog,
        now,
        specs=[_spec(0, _field("region")), _spec(1, void)],
        partitions=[_partition(0, ["eu"]), _partition(1, [None])],
    )
    compaction = _plan(planner, now).operations[0]
    assert (compaction.operation, _selected(compaction)) == ("rewrite_data_files", [])


def test_each_save_purges_by_the_configured_retention(tables_repo, catalog, resolve_applicable_policy, now):
    """With a retention of one hour a 2 h old reconciliation that is not the latest is gone and the latest stays."""
    reconciliations = InMemoryTableReconciliationsRepo()
    service = reconcile_service_on_fakes(
        tables_repo,
        catalog,
        resolve_applicable_policy,
        reconciliations_repo=reconciliations,
        retention=timedelta(hours=1),
    )
    _table(tables_repo, now)
    _three_regions(catalog, now)
    old = saved_reconciliation(
        reconciliations,
        reconciliation_id="rc-00000000000000000000000900",
        table_uuid="u-1",
        reconciled_at=now - timedelta(hours=2),
    )
    _plan(service, now)
    assert reconciliations.get(old.id) is None
    assert _latest(reconciliations).reconciled_at == now


def test_the_plan_uses_the_injected_selection(tables_repo, catalog, resolve_applicable_policy, now):
    """The plan assesses with the partition selection it was given."""
    free = reconcile_service_on_fakes(
        tables_repo,
        catalog,
        resolve_applicable_policy,
        partition_selection=PartitionSelectionSettings.platform_default().with_changes(quiet_period=timedelta(0)),
    )
    _table(tables_repo, now)
    _observe(
        catalog,
        now,
        specs=[_spec(0, _field("region"))],
        partitions=[_partition(0, ["eu"], written=now)],
    )
    assert "rewrite_data_files" in [o.operation for o in _plan(free, now).operations]


def test_compaction_starts_at_the_remembered_size(planner, tables_repo, catalog, now):
    """A compaction starts at the size the table remembers for it, whatever the size of its data."""
    table = _table(tables_repo, now)
    table.record_operation_result(OPS.REWRITE_DATA_FILES, True, now - timedelta(days=30), size=ComputeSize.M)
    _three_regions(catalog, now, size=2 * 1024**3)
    compaction = _plan(planner, now).operations[0]
    assert (compaction.operation, compaction.start_size) == ("rewrite_data_files", "M")


def test_plan_output_has_no_candidate_fields():
    """A plan names no compaction candidates, no narrowed filter sets, no early next check and no checks."""
    assert {"candidate_partitions", "filter_sets"}.isdisjoint(ReconcileTableUseCaseOutput.Operation.model_fields)
    assert {"candidate_partitions", "filter_sets", "next_check_at"}.isdisjoint(ReconcileTableUseCaseOutput.model_fields)
    assert "checks" not in ReconcileTableUseCaseOutput.model_fields
    assert not hasattr(ReconcileTableUseCaseOutput, "CandidatePartition")


def test_plan_input_has_no_run_id():
    """A plan is not asked for the run it starts: it claims nothing for it."""
    assert "run_id" not in ReconcileTableUseCaseInput.model_fields


def test_plan_orders_operations_and_builds_their_content(planner, tables_repo, catalog, now):
    """The plan orders its operations and builds what each job does: ages and counts as the policy resolves them."""
    _table(tables_repo, now)
    _observe(catalog, now)
    plan = _plan(planner, now)
    assert [o.operation for o in plan.operations] == [
        "rewrite_data_files",
        "rewrite_manifests",
        "expire_snapshots",
        "remove_orphan_files",
    ]
    by_op = {o.operation: o for o in plan.operations}
    assert by_op["rewrite_manifests"].content == {"operation": "rewrite_manifests", "options": {}}
    assert by_op["expire_snapshots"].content == {
        "operation": "expire_snapshots",
        "older_than": "2026-10-23T12:00:00Z",
        "retain_last": 10,
        "options": {},
    }
    assert by_op["remove_orphan_files"].content == {
        "operation": "remove_orphan_files",
        "older_than": "2026-10-21T12:00:00Z",
        "options": {},
    }
    assert plan.schedule_interval_seconds == 3600


def test_plan_target_file_size_comes_from_the_table(planner, tables_repo, catalog, policies, now):
    """The target file size is the table's property; the interval is the applicable policy's schedule."""
    target = RewriteDataFilesTarget(reducible_files=AtMost(at_most=0))
    policy = policy_with_operation(
        _every(DEFAULT, timedelta(minutes=5)), OPS.REWRITE_DATA_FILES, RewriteDataFilesSpec(target=target)
    )
    _use_policy(policies, now, policy)
    _table(tables_repo, now)
    _observe(
        catalog,
        now,
        properties={"write.target-file-size-bytes": "1024"},
        specs=[_spec(0)],
        partitions=[_partition(0, [], files=20, size=2000)],
    )
    plan = _plan(planner, now)
    assert plan.operations[0].content["target_file_size_bytes"] == 1024
    assert plan.schedule_interval_seconds == 300


def test_plan_whole_table_compaction_selects_no_partitions(planner, tables_repo, catalog, now):
    """A compaction of an unpartitioned table selects no partitions."""
    _table(tables_repo, now)
    _observe(
        catalog,
        now,
        specs=[_spec(0)],
        partitions=[_partition(0, [], files=20)],
    )
    compaction = _plan(planner, now).operations[0]
    assert compaction.operation == "rewrite_data_files"
    assert _selected(compaction) == []


def test_scheduled_plan_respects_cooldown(planner, tables_repo, catalog, now):
    """A scheduled plan respects the cooldown."""
    table = _table(tables_repo, now)
    for op in OPS.ordered():
        table.record_operation_result(op, True, now - timedelta(minutes=1), size=ComputeSize.S)
    _observe(catalog, now)
    plan = _plan(planner, now)
    assert (plan.status, plan.operations) == ("planned", ())
    table.operation_states = {}
    control = _plan(planner, now)
    assert "rewrite_data_files" in [o.operation for o in control.operations]


def test_plan_uses_the_injected_cooldowns(tables_repo, catalog, resolve_applicable_policy, metrics_store, now):
    """With no compaction cooldown a table is due again right after an attempt, as the injected cooldowns say."""
    table = _table(tables_repo, now)
    table.record_operation_result(OPS.REWRITE_DATA_FILES, True, now, size=ComputeSize.S)
    _observe(catalog, now)
    reconciliations = InMemoryTableReconciliationsRepo()
    held = ReconcileTableService(
        tables_repo, catalog, resolve_applicable_policy, reconciliations, metrics_store=metrics_store
    )
    free = ReconcileTableService(
        tables_repo,
        catalog,
        resolve_applicable_policy,
        reconciliations,
        metrics_store=metrics_store,
        cooldowns=OperationCooldowns.platform_default().with_changes(rewrite_data_files=timedelta(0)),
    )
    assert "rewrite_data_files" not in [o.operation for o in _plan(held, now).operations]
    assert "rewrite_data_files" in [o.operation for o in _plan(free, now).operations]


def test_manual_plan_ignores_disabled_and_cooldown(planner, tables_repo, catalog, policies, now):
    """A manual plan ignores both an operation the policy leaves out and the cooldown."""
    _use_policy(policies, now, policy_with_operation(DEFAULT, OPS.REWRITE_DATA_FILES, None))
    table = _table(tables_repo, now)
    table.record_operation_result(OPS.REMOVE_ORPHAN_FILES, True, now, size=ComputeSize.S)
    _observe(catalog, now)
    plan = _plan(planner, now, ["remove_orphan_files", "rewrite_data_files"])
    assert plan.status == "planned"
    assert [o.operation for o in plan.operations] == [
        "rewrite_data_files",
        "remove_orphan_files",
    ]
    assert plan.operations[0].content == {
        "operation": "rewrite_data_files",
        "target_file_size_bytes": 536870912,
        "options": {},
        "partitions": [],
    }
    assert plan.operations[1].content["older_than"] == "2026-10-21T12:00:00Z"


def test_manual_plan_without_a_catalog_observation_is_skipped_not_found(planner, tables_repo, now):
    """A manual plan for a table missing from the catalog is skipped as not found."""
    _table(tables_repo, now)
    plan = _plan(planner, now, ["rewrite_manifests"])
    assert (plan.status, plan.reason, plan.operations) == ("skip", "not_found", ())


@pytest.mark.parametrize("manual", [None, ["rewrite_manifests"]])
def test_plan_skips_when_catalog_table_has_a_different_uuid(planner, tables_repo, catalog, now, manual):
    """A plan is skipped as not found when the catalog table has a different uuid."""
    _table(tables_repo, now)
    _observe(catalog, now, table_uuid="u-recreated")
    plan = _plan(planner, now, manual)
    assert (plan.status, plan.reason, plan.operations) == ("skip", "not_found", ())


def test_manual_plan_rejects_unknown_or_empty_operations(planner, tables_repo, now):
    """A manual plan with unknown or no operations is rejected."""
    _table(tables_repo, now)
    with pytest.raises(ValidationError):
        _plan(planner, now, ["defragment"])
    with pytest.raises(ValidationError):
        _plan(planner, now, [])


# --- applicable policy ---


def test_plan_output_names_resolved_policy(
    planner, tables_repo, catalog, policies, catalogs_repo, namespaces_repo, now
):
    """The plan names the policy it applied, its version and where it is attached."""
    _table(tables_repo, now)
    _observe(catalog, now)
    gold = _every(DEFAULT, timedelta(minutes=10)).with_changes(dry_run=True)
    created = CreateTableMaintenancePolicyService(policies, clock=lambda: now).execute(
        CreateTableMaintenancePolicyUseCaseInput(name="gold", content=gold.to_primitives())
    )
    AttachTableMaintenancePolicyService(
        policies,
        catalogs_repo,
        namespaces_repo,
        tables_repo,
        catalog,
        RecordingSendTableChangeGateway(),
        clock=lambda: now,
    ).execute(
        AttachTableMaintenancePolicyUseCaseInput(target_type="namespace", path=("iceberg", "sales"), policy_name="gold")
    )
    plan = _plan(planner, now)
    assert (plan.policy_id, plan.policy_name, plan.policy_version) == (created.id, "gold", 1)
    assert plan.policy_target == {"type": "namespace", "path": ["iceberg", "sales"]}
    assert (plan.schedule_interval_seconds, plan.dry_run) == (600, True)


def test_plan_with_nothing_attached_names_the_default_policy(planner, tables_repo, catalog, now):
    """With nothing attached, the plan applies the default policy and has no target."""
    _table(tables_repo, now)
    _observe(catalog, now)
    plan = _plan(planner, now)
    assert (plan.policy_id, plan.policy_version, plan.policy_target) == (DEFAULT_POLICY_ID.value, 1, None)


def test_skipped_plan_names_the_policy_for_its_interval(planner, tables_repo, policies, now):
    """A skipped plan of a known table takes its interval from the applicable policy."""
    _use_policy(policies, now, _every(DEFAULT, timedelta(minutes=2)))
    _table(tables_repo, now).unmanage(UNMANAGED.decided_by, now)
    plan = _plan(planner, now)
    assert (plan.reason, plan.schedule_interval_seconds, plan.policy_id, plan.policy_name, plan.policy_version) == (
        "unmanaged",
        120,
        DEFAULT_POLICY_ID.value,
        "default",
        2,
    )


def test_the_plan_carries_the_schedule_and_the_debounce(planner, tables_repo, catalog, policies, now):
    """The plan carries the policy's schedule interval and commit debounce, None without ``catalog_commit``."""
    _table(tables_repo, now)
    _observe(catalog, now)
    every = _every(DEFAULT, timedelta(minutes=10))
    commit = CatalogCommitTrigger(debounce=timedelta(minutes=2))
    _use_policy(policies, now, every.with_changes(on=every.on.with_changes(catalog_commit=commit)))
    plan = _plan(planner, now)
    assert (plan.schedule_interval_seconds, plan.catalog_commit_debounce_seconds) == (600, 120)
    UpdateTableMaintenancePolicyService(
        policies,
        InMemoryCatalogsRepo(),
        InMemoryNamespacesRepo(),
        InMemoryTablesRepo(),
        RecordingSendTableChangeGateway(),
        clock=lambda: now,
    ).execute(
        UpdateTableMaintenancePolicyUseCaseInput(
            name=DEFAULT_POLICY_NAME,
            content=every.with_changes(on=every.on.with_changes(catalog_commit=None)).to_primitives(),
            version=2,
        )
    )
    plan = _plan(planner, now)
    assert (plan.schedule_interval_seconds, plan.catalog_commit_debounce_seconds) == (600, None)


def test_a_skipped_plan_carries_the_debounce(planner, tables_repo, policies, now):
    """A skipped plan carries the applicable policy's debounce; an unknown table answers the platform default's."""
    _table(tables_repo, now).unmanage(UNMANAGED.decided_by, now)
    assert _plan(planner, now).catalog_commit_debounce_seconds == 300
    unknown = _plan(planner, now, uuid="missing")
    assert (unknown.schedule_interval_seconds, unknown.catalog_commit_debounce_seconds) == (3600, 300)


# --- checks and dry run ---


def _latest(reconciliations, uuid="u-1"):
    """Return the reconciliation of the table saved last."""
    return reconciliations.latest_for(TableId(uuid))


def _checks(reconciliations, uuid="u-1"):
    """Return the assessments of the reconciliation saved last, by operation."""
    return {a.operation.value: a for a in _latest(reconciliations, uuid).assessments}


def _assessed(planner, reconciliations, now, manual=None):
    """Reconcile the table and return the assessments of the reconciliation it saved, by operation."""
    _plan(planner, now, manual)
    return _checks(reconciliations)


def test_scheduled_plan_reports_a_check_per_operation(planner, tables_repo, catalog, policies, now, reconciliations):
    """A scheduled plan reports one check per operation with its reason and measurements."""
    _use_policy(policies, now, policy_with_operation(DEFAULT, OPS.REWRITE_MANIFESTS, None))
    table = _table(tables_repo, now)
    table.record_operation_result(OPS.EXPIRE_SNAPSHOTS, True, now - timedelta(minutes=1), size=ComputeSize.S)
    _observe(catalog, now)
    plan = _plan(planner, now)
    checks = _checks(reconciliations)
    assert [c.operation for c in _latest(reconciliations).assessments] == [o.value for o in OPS.ordered()]
    assert checks["rewrite_data_files"].reason == "drifted"
    assert checks["rewrite_manifests"].reason == "not_in_policy"
    assert checks["expire_snapshots"].reason == "in_run_cooldown"
    assert checks["expire_snapshots"].next_eligible_at is not None
    assert checks["rewrite_data_files"].next_eligible_at is None
    first = checks["rewrite_data_files"].measurements[0]
    assert (first.key, first.unit, first.comparison, first.met) == ("reducible_files", "count", ">", True)
    assert isinstance(first.observed, int)
    due = {"drifted", "run_cooldown_elapsed"}
    assert [o.operation for o in plan.operations] == [
        c.operation for c in _latest(reconciliations).assessments if c.reason in due
    ]
    assert plan.dry_run is False
    assert plan.table_found is True


def test_dry_run_plans_no_operations_but_reports_due(planner, tables_repo, catalog, policies, now, reconciliations):
    """In dry run a scheduled plan has no operations while its checks still say due."""
    _use_policy(policies, now, DEFAULT.with_changes(dry_run=True))
    _table(tables_repo, now)
    _observe(catalog, now)
    plan = _plan(planner, now)
    assert (plan.status, plan.operations, plan.dry_run) == ("planned", (), True)
    assert _checks(reconciliations)["rewrite_data_files"].reason == "drifted"


def test_manual_plan_runs_in_dry_run(planner, tables_repo, catalog, policies, now):
    """A manual plan still returns its operations when the table is in dry run."""
    _use_policy(policies, now, DEFAULT.with_changes(dry_run=True))
    _table(tables_repo, now)
    _observe(catalog, now)
    plan = _plan(planner, now, ["rewrite_manifests"])
    assert [o.operation for o in plan.operations] == ["rewrite_manifests"]
    assert plan.dry_run is True


def test_manual_plan_marks_unrequested_not_requested(planner, tables_repo, catalog, now, reconciliations):
    """A manual plan marks the requested operations manually requested and the rest not requested."""
    _table(tables_repo, now)
    _observe(catalog, now)
    _plan(planner, now, ["rewrite_manifests"])
    reasons = {c.operation: c.reason for c in _latest(reconciliations).assessments}
    assert reasons == {
        "rewrite_data_files": "not_requested",
        "rewrite_manifests": "manually_requested",
        "expire_snapshots": "not_requested",
        "remove_orphan_files": "not_requested",
    }
    assert all(c.measurements == () and c.next_eligible_at is None for c in _latest(reconciliations).assessments)


def test_a_check_carries_the_evidence_of_its_reason(planner, tables_repo, catalog, now, reconciliations):
    """A check carries the operation's last run and failed runs in a row, and no mark or write it does not have."""
    table = _table(tables_repo, now)
    last = now - timedelta(minutes=1)
    table.record_operation_result(OPS.EXPIRE_SNAPSHOTS, False, last)
    _observe(catalog, now)
    check = _assessed(planner, reconciliations, now)["expire_snapshots"]
    assert (check.reason, check.last_run_at, check.consecutive_failures) == ("in_failure_backoff", last, 1)
    assert (check.intervention_reason, check.last_written_at) == (None, None)


def test_a_needs_manual_intervention_check_carries_the_marks_reason(
    planner, tables_repo, catalog, now, reconciliations
):
    """The check of an operation needing manual intervention carries the reason of its mark."""
    table = _table(tables_repo, now)
    _observe(catalog, now)
    _mark_under_current_policy(planner, table, tables_repo, now)
    check = _assessed(planner, reconciliations, now)["rewrite_data_files"]
    assert (check.reason, check.intervention_reason) == ("needs_manual_intervention", "out of memory at size L")


def test_a_waiting_check_carries_the_latest_write(planner, tables_repo, catalog, now, reconciliations):
    """The check of a compaction waiting for writes carries the latest write among the waiting partitions."""
    _table(tables_repo, now)
    written = now - timedelta(seconds=10)
    _observe(catalog, now, specs=[_spec(0, _field("region"))], partitions=[_partition(0, ["eu"], written=written)])
    check = _assessed(planner, reconciliations, now)["rewrite_data_files"]
    assert (check.reason, check.last_written_at) == ("waiting_for_writes", written)


def test_missing_table_is_not_found_in_maintenance(planner, now, reconciliations):
    """A table missing from maintenance is skipped as dropped, flagged not found and not recorded."""
    plan = _plan(planner, now, uuid="missing")
    assert (plan.status, plan.reason, plan.table_found, plan.recorded, plan.dry_run) == (
        "skip",
        "dropped",
        False,
        False,
        False,
    )
    assert reconciliations.list_all() == []


def test_unmanaged_table_skips_with_table_found(planner, tables_repo, now, reconciliations):
    """An unmanaged table is skipped but the table is found."""
    _table(tables_repo, now).unmanage(UNMANAGED.decided_by, now)
    plan = _plan(planner, now)
    assert (plan.status, plan.reason, plan.table_found, plan.recorded) == ("skip", "unmanaged", True, True)
    saved = _latest(reconciliations)
    assert (saved.outcome, saved.skip_reason, saved.assessments) == (ReconciliationOutcome.SKIPPED, "unmanaged", ())


def _saved_metrics(metrics_store):
    """Return the metrics saved for the table ``u-1``."""
    return metrics_store.get(TableId("u-1"))


def _hold_metrics(metrics_store, now):
    """Leave metrics saved for ``u-1``, as a reconcile that ran before this one did."""
    metrics_store.save(
        TableMetrics(
            table_id=TableId("u-1"),
            observed_at=now - timedelta(hours=1),
            data_files=5,
            position_delete_files=0,
            equality_delete_files=0,
            deletion_vectors=0,
            data_size_bytes=1,
            data_records=1,
            position_delete_records=0,
            equality_delete_records=0,
            reducible_files=0,
            manifests=1,
            manifests_size_bytes=1,
            manifest_added_entries=0,
            manifest_existing_entries=0,
            manifest_deleted_entries=0,
            snapshots=1,
        )
    )


def test_scheduled_plan_saves_the_tables_metrics(planner, tables_repo, catalog, metrics_store, now):
    """A scheduled plan saves the metrics of the table it observed, as of the plan's time."""
    _table(tables_repo, now)
    _observe(catalog, now)
    _plan(planner, now)
    saved = _saved_metrics(metrics_store)
    assert (saved.data_files, saved.observed_at) == (20, now)
    assert (saved.snapshots, saved.manifests) == (12, 6)


def test_manual_plan_saves_metrics_too(planner, tables_repo, catalog, metrics_store, now):
    """A manual plan saves the table's metrics as well."""
    _table(tables_repo, now)
    _observe(catalog, now)
    _plan(planner, now, ["rewrite_manifests"])
    assert _saved_metrics(metrics_store).observed_at == now


def test_dry_run_plan_saves_metrics_too(planner, tables_repo, catalog, policies, metrics_store, now):
    """A table in dry run still has its metrics saved: only the plan is emptied."""
    _use_policy(policies, now, DEFAULT.with_changes(dry_run=True))
    _table(tables_repo, now)
    _observe(catalog, now)
    plan = _plan(planner, now)
    assert plan.dry_run is True
    assert _saved_metrics(metrics_store).data_files == 20


def test_plan_of_a_policy_without_compaction_still_saves_reducible_files(
    planner, tables_repo, catalog, policies, metrics_store, now
):
    """The reducible files are the table's state, so a policy with no compaction still gets them."""
    _use_policy(policies, now, policy_with_only_operation(OPS.EXPIRE_SNAPSHOTS))
    _table(tables_repo, now)
    _observe(catalog, now)
    _plan(planner, now)
    assert _saved_metrics(metrics_store).reducible_files == 18


def _database_down(_metrics):
    raise RuntimeError("metrics database is down")


@pytest.mark.parametrize("failure", ["save", "measure"])
def test_a_metrics_failure_leaves_the_plan_alone(
    failure,
    tables_repo,
    catalog,
    resolve_applicable_policy,
    policies,
    metrics_store,
    monkeypatch,
    caplog,
    now,
    reconciliations,
):
    """A metrics store that fails or an observation that cannot be measured costs only a warning, not the plan."""
    planner = reconcile_service_on_fakes(
        tables_repo, catalog, resolve_applicable_policy, metrics_store, reconciliations_repo=reconciliations
    )
    table = _table(tables_repo, now)
    if failure == "save":
        _observe(catalog, now)
        monkeypatch.setattr(metrics_store, "save", _database_down)
    else:
        # more deletion vectors than position delete files: measuring gives a negative count
        _observe(catalog, now, partitions=[_partition(0, ["eu"]).with_changes(deletion_vector_count=3)])
    _mark_under_current_policy(planner, table, tables_repo, now)
    _use_policy(policies, now, DEFAULT)
    caplog.clear()
    with caplog.at_level("WARNING"):
        plan = _plan(planner, now)
    assert plan.status == "planned"
    assert _checks(reconciliations)["rewrite_data_files"].reason == "drifted"
    assert tables_repo.get(TableId("u-1")).operation_state(OPS.REWRITE_DATA_FILES).attention is None
    assert _saved_metrics(metrics_store) is None
    assert any("u-1" in record.getMessage() for record in caplog.records if record.levelname == "WARNING")


def test_unmanaged_table_loses_its_metrics(planner, tables_repo, metrics_store, now):
    """A plan of an unmanaged table forgets its metrics."""
    _table(tables_repo, now).unmanage(UNMANAGED.decided_by, now)
    _hold_metrics(metrics_store, now)
    _plan(planner, now)
    assert _saved_metrics(metrics_store) is None


def test_an_undecided_table_is_skipped_as_unmanaged(planner, tables_repo, catalog, metrics_store, now):
    """An undecided table is not managed, so its plan is a skip with the unmanaged reason and no metrics are kept."""
    tables_repo.create(Table.register_undecided(TableId("u-1"), NAME, now))
    _observe(catalog, now)
    _hold_metrics(metrics_store, now)
    result = _plan(planner, now)
    assert (result.status, result.reason) == ("skip", "unmanaged")
    assert result.operations == ()
    assert _saved_metrics(metrics_store) is None


def test_dropped_table_loses_its_metrics(planner, tables_repo, metrics_store, now):
    """A plan of a dropped table forgets its metrics."""
    _table(tables_repo, now).mark_dropped(now)
    _hold_metrics(metrics_store, now)
    _plan(planner, now)
    assert _saved_metrics(metrics_store) is None


def test_table_gone_from_the_catalog_loses_its_metrics(planner, tables_repo, metrics_store, now):
    """A plan of a table the catalog no longer has forgets its metrics."""
    _table(tables_repo, now)
    _hold_metrics(metrics_store, now)
    _plan(planner, now)
    assert _saved_metrics(metrics_store) is None


def test_catalog_table_with_another_uuid_loses_its_metrics(planner, tables_repo, catalog, metrics_store, now):
    """A plan whose catalog table has another uuid forgets the metrics of the table it knew."""
    _table(tables_repo, now)
    _observe(catalog, now, table_uuid="u-recreated")
    _hold_metrics(metrics_store, now)
    _plan(planner, now)
    assert _saved_metrics(metrics_store) is None


def test_unknown_table_loses_its_metrics(planner, metrics_store, now):
    """A plan of a table maintenance does not know forgets any metrics left for it."""
    _hold_metrics(metrics_store, now)
    _plan(planner, now)
    assert _saved_metrics(metrics_store) is None


def _forget_fails(_table_id):
    raise RuntimeError("metrics database is down")


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        ("unmanaged", "unmanaged"),
        ("dropped", "dropped"),
        ("gone_from_catalog", "not_found"),
        ("unknown", "dropped"),
    ],
)
def test_a_metrics_delete_failure_leaves_the_skip_alone(
    setup, reason, planner, tables_repo, metrics_store, monkeypatch, caplog, now
):
    """A metrics store that fails to forget a skipped table costs only a warning; the skip is returned as is."""
    if setup == "unmanaged":
        _table(tables_repo, now).unmanage(UNMANAGED.decided_by, now)
    elif setup == "dropped":
        _table(tables_repo, now).mark_dropped(now)
    elif setup == "gone_from_catalog":
        _table(tables_repo, now)
    expected = _plan(planner, now)
    monkeypatch.setattr(metrics_store, "delete", _forget_fails)
    caplog.clear()
    with caplog.at_level("WARNING"):
        plan = _plan(planner, now)
    assert (plan.status, plan.reason) == ("skip", reason)
    assert plan == expected
    assert any("u-1" in record.getMessage() for record in caplog.records if record.levelname == "WARNING")


def test_a_scheduled_pass_saves_its_assessments(planner, tables_repo, catalog, policies, now, reconciliations):
    """A scheduled pass saves an assessment per operation (due, not in policy, in cooldown), its start pending."""
    _use_policy(policies, now, policy_with_operation(DEFAULT, OPS.REWRITE_MANIFESTS, None))
    table = _table(tables_repo, now)
    table.record_operation_result(OPS.EXPIRE_SNAPSHOTS, True, now - timedelta(minutes=1), size=ComputeSize.S)
    _observe(catalog, now)
    assert _plan(planner, now).recorded is True
    record = _latest(reconciliations)
    results = {a.operation.value: a.reason.value for a in record.assessments}
    assert results["rewrite_manifests"] == "not_in_policy"
    assert results["expire_snapshots"] == "in_run_cooldown"
    assert results["rewrite_data_files"] == "drifted"
    assert record.plan_start is PlanStart.PENDING


def test_a_manual_pass_saves_its_assessments(planner, tables_repo, catalog, now, reconciliations):
    """A manual pass saves the requested operation manually requested and the others not requested."""
    _table(tables_repo, now)
    _observe(catalog, now)
    _plan(planner, now, ["rewrite_data_files"])
    record = _latest(reconciliations)
    results = {a.operation.value: a.reason.value for a in record.assessments}
    assert results["rewrite_data_files"] == "manually_requested"
    assert results["expire_snapshots"] == "not_requested"
    assert record.plan_start is PlanStart.PENDING
    assert {reason.value: n for reason, n in record.wake_reasons.items()} == {"manual_run": 1}


def test_a_waiting_assessment_is_saved(planner, tables_repo, catalog, now, reconciliations):
    """A compaction waiting for writes is saved so, with when it may run and the latest write."""
    _table(tables_repo, now)
    _observe(
        catalog,
        now,
        specs=[_spec(0, _field("region"))],
        partitions=[_partition(0, ["eu"], written=now - timedelta(seconds=10))],
    )
    _plan(planner, now)
    compaction = _checks(reconciliations)["rewrite_data_files"]
    assert (compaction.reason, compaction.last_written_at) == ("waiting_for_writes", now - timedelta(seconds=10))


# --- needs attention and start size ---


def _mark_under_current_policy(planner, table, tables_repo, now, op=OPS.REWRITE_DATA_FILES):
    """Mark ``op`` as needing attention under the policy that applies now."""
    first = _plan(planner, now)
    applied = AppliedPolicyRef(
        policy_id=TableMaintenancePolicyId(first.policy_id), version=first.policy_version, target=first.policy_target
    )
    mark = AttentionMark(
        since=now,
        reason="out of memory at size L",
        policy=applied,
        policy_name=TableMaintenancePolicyName(value=first.policy_name),
    )
    table.mark_needs_attention(op, mark, now)
    tables_repo.update(table)


def test_plan_reports_needs_attention_in_its_checks(planner, tables_repo, catalog, now, reconciliations):
    """An operation that needs attention under the applicable policy is reported and not planned."""
    table = _table(tables_repo, now)
    _observe(catalog, now)
    _mark_under_current_policy(planner, table, tables_repo, now)
    plan = _plan(planner, now)
    assert _checks(reconciliations)["rewrite_data_files"].reason == "needs_manual_intervention"
    assert "rewrite_data_files" not in [o.operation for o in plan.operations]
    assert "expire_snapshots" in [o.operation for o in plan.operations]


def test_plan_after_a_policy_change_plans_the_marked_operation(
    planner, tables_repo, catalog, policies, now, reconciliations
):
    """Once another policy version applies, the plan lifts the mark for good and plans the operation again."""
    table = _table(tables_repo, now)
    _observe(catalog, now)
    _mark_under_current_policy(planner, table, tables_repo, now)
    _use_policy(policies, now, DEFAULT)
    assert _assessed(planner, reconciliations, now)["rewrite_data_files"].reason == "drifted"
    assert tables_repo.get(TableId("u-1")).operation_state(OPS.REWRITE_DATA_FILES).attention is None


def test_a_mark_set_under_an_attached_policy_is_kept_by_its_id_version_and_typed_target(
    planner, tables_repo, catalog, policies, catalogs_repo, namespaces_repo, now, reconciliations
):
    """An attached policy is referred to by its id, version and the target it is attached to, typed."""
    table = _table(tables_repo, now)
    _observe(catalog, now)
    created = CreateTableMaintenancePolicyService(policies, clock=lambda: now).execute(
        CreateTableMaintenancePolicyUseCaseInput(name="gold", content=DEFAULT.to_primitives())
    )
    AttachTableMaintenancePolicyService(
        policies,
        catalogs_repo,
        namespaces_repo,
        tables_repo,
        catalog,
        RecordingSendTableChangeGateway(),
        clock=lambda: now,
    ).execute(
        AttachTableMaintenancePolicyUseCaseInput(target_type="namespace", path=("iceberg", "sales"), policy_name="gold")
    )
    marked = AppliedPolicyRef(
        policy_id=TableMaintenancePolicyId(created.id),
        version=1,
        target=PolicyTarget(type=PolicyTargetType.NAMESPACE, path=("iceberg", "sales")),
    )
    table.mark_needs_attention(
        OPS.REWRITE_DATA_FILES,
        AttentionMark(
            since=now,
            reason="out of memory at size L",
            policy=marked,
            policy_name=TableMaintenancePolicyName(value="gold"),
        ),
        now,
    )
    tables_repo.update(table)
    assert _assessed(planner, reconciliations, now)["rewrite_data_files"].reason == "needs_manual_intervention"
    assert tables_repo.get(TableId("u-1")).operation_state(OPS.REWRITE_DATA_FILES).attention is not None


def test_a_mark_set_under_the_platform_default_is_kept_without_a_target(
    planner, tables_repo, catalog, now, reconciliations
):
    """The platform default, attached to nothing, is referred to without a target."""
    table = _table(tables_repo, now)
    _observe(catalog, now)
    marked = AppliedPolicyRef(policy_id=DEFAULT_POLICY_ID, version=1)
    table.mark_needs_attention(
        OPS.REWRITE_DATA_FILES,
        AttentionMark(
            since=now,
            reason="out of memory at size L",
            policy=marked,
            policy_name=TableMaintenancePolicyName(value=DEFAULT_POLICY_NAME),
        ),
        now,
    )
    tables_repo.update(table)
    assert _assessed(planner, reconciliations, now)["rewrite_data_files"].reason == "needs_manual_intervention"
    assert tables_repo.get(TableId("u-1")).operation_state(OPS.REWRITE_DATA_FILES).attention is not None


def test_a_plan_under_the_marking_policy_saves_nothing(planner, tables_repo, catalog, log, now):
    """A plan that finds every mark under the policy that applies leaves the table as it is."""
    table = _table(tables_repo, now)
    _observe(catalog, now)
    _mark_under_current_policy(planner, table, tables_repo, now)
    track_calls(tables_repo, "update", "tables.update", log, lambda t: t.id.value)
    _plan(planner, now)
    assert log == []


def test_a_concurrent_change_while_lifting_raises_concurrent_update_error(
    planner, tables_repo, catalog, policies, now, reconciliations
):
    """A change that lands while the catalog is read refuses the save that lifts a mark; the error propagates.

    The table is not read again: the activity retries the whole reconcile, which reads it afresh. The
    change stands, the mark stays and no reconciliation is saved.
    """
    table = _table(tables_repo, now)
    _observe(catalog, now)
    _mark_under_current_policy(planner, table, tables_repo, now)
    _use_policy(policies, now, DEFAULT)
    stored_get = tables_repo.get
    tables_repo.get = lambda table_id: copy.deepcopy(stored_get(table_id))
    renamed = TableName(catalog="iceberg", namespace="sales", table="orders_v2")
    observe = catalog.observe_table

    def observe_while_the_table_changes(ref):
        concurrent = tables_repo.get(TableId("u-1"))
        concurrent.rename(renamed, now)
        concurrent.unmanage(UNMANAGED.decided_by, now)
        tables_repo.update(concurrent)
        return observe(ref)

    catalog.observe_table = observe_while_the_table_changes
    saved_before = len(reconciliations.list_all())
    with pytest.raises(ConcurrentUpdateError):
        _plan(planner, now)
    stored = stored_get(TableId("u-1"))
    assert stored.name == renamed
    assert not stored.is_managed
    assert stored.operation_state(OPS.REWRITE_DATA_FILES).attention is not None
    assert len(reconciliations.list_all()) == saved_before


def test_a_table_dropped_while_the_catalog_was_read_stays_dropped(planner, tables_repo, catalog, policies, now):
    """A drop that lands while the catalog is read refuses the save that lifts a mark, and is not undone."""
    table = _table(tables_repo, now)
    _observe(catalog, now)
    _mark_under_current_policy(planner, table, tables_repo, now)
    _use_policy(policies, now, DEFAULT)
    stored_get = tables_repo.get
    tables_repo.get = lambda table_id: copy.deepcopy(stored_get(table_id))
    observe = catalog.observe_table

    def observe_while_the_table_is_dropped(ref):
        concurrent = tables_repo.get(TableId("u-1"))
        concurrent.mark_dropped(now)
        tables_repo.update(concurrent)
        return observe(ref)

    catalog.observe_table = observe_while_the_table_is_dropped
    with pytest.raises(ConcurrentUpdateError):
        _plan(planner, now)
    assert stored_get(TableId("u-1")).status == TableStatus.DROPPED


def test_detaching_the_new_policy_does_not_bring_the_block_back(
    planner, tables_repo, catalog, policies, catalogs_repo, namespaces_repo, now, reconciliations
):
    """A mark lifted because another policy applied stays lifted when the earlier policy applies again."""
    table = _table(tables_repo, now)
    _observe(catalog, now)
    _mark_under_current_policy(planner, table, tables_repo, now)
    CreateTableMaintenancePolicyService(policies, clock=lambda: now).execute(
        CreateTableMaintenancePolicyUseCaseInput(name="gold", content=DEFAULT.to_primitives())
    )
    AttachTableMaintenancePolicyService(
        policies,
        catalogs_repo,
        namespaces_repo,
        tables_repo,
        catalog,
        RecordingSendTableChangeGateway(),
        clock=lambda: now,
    ).execute(
        AttachTableMaintenancePolicyUseCaseInput(target_type="namespace", path=("iceberg", "sales"), policy_name="gold")
    )
    assert _assessed(planner, reconciliations, now)["rewrite_data_files"].reason == "drifted"
    DetachTableMaintenancePolicyService(
        policies, catalogs_repo, namespaces_repo, tables_repo, RecordingSendTableChangeGateway(), clock=lambda: now
    ).execute(
        DetachTableMaintenancePolicyUseCaseInput(policy_name="gold", target_type="namespace", path=("iceberg", "sales"))
    )
    plan = _plan(planner, now)
    assert plan.policy_id == DEFAULT_POLICY_ID.value
    assert _checks(reconciliations)["rewrite_data_files"].reason == "drifted"


def test_plan_starts_each_operation_at_its_remembered_size(planner, tables_repo, catalog, now):
    """A planned operation starts at the size of its last success, or S."""
    table = _table(tables_repo, now)
    table.record_operation_result(OPS.REWRITE_DATA_FILES, True, now - timedelta(days=30), size=ComputeSize.M)
    _observe(catalog, now)
    sizes = {o.operation: o.start_size for o in _plan(planner, now).operations}
    assert sizes["rewrite_data_files"] == "M"
    assert sizes["expire_snapshots"] == "S"


def test_manual_plan_starts_at_the_remembered_size(planner, tables_repo, catalog, now):
    """A manual plan also starts each operation at its remembered size."""
    table = _table(tables_repo, now)
    table.record_operation_result(OPS.REWRITE_DATA_FILES, True, now, size=ComputeSize.L)
    _observe(catalog, now)
    plan = _plan(planner, now, ["rewrite_data_files"])
    assert [(o.operation, o.start_size) for o in plan.operations] == [("rewrite_data_files", "L")]


def test_reconciliation_records_needs_attention(planner, tables_repo, catalog, now, reconciliations):
    """The needs-attention check of a plan is recorded as needing manual intervention."""
    table = _table(tables_repo, now)
    _observe(catalog, now)
    _mark_under_current_policy(planner, table, tables_repo, now)
    assert _assessed(planner, reconciliations, now)["rewrite_data_files"].reason == "needs_manual_intervention"


# --- the saved reconciliation ---


def test_reconcile_saves_the_reconciliation_it_decided(planner, tables_repo, catalog, now, reconciliations):
    """A pass saves its reconciliation under the given id, with its wake reasons, policy and pending start."""
    _table(tables_repo, now)
    _observe(catalog, now)
    output = planner.execute(
        ReconcileTableUseCaseInput(
            reconciliation_id="rc-00000000000000000000000abc",
            table_uuid="u-1",
            now=now,
            wake_reasons={"catalog_commit": 3, "schedule": 1},
        )
    )
    (saved,) = reconciliations.list_all()
    assert (saved.id.value, saved.table_uuid, saved.reconciled_at) == (
        "rc-00000000000000000000000abc",
        TableId("u-1"),
        now,
    )
    assert {reason.value: n for reason, n in saved.wake_reasons.items()} == {"catalog_commit": 3, "schedule": 1}
    assert (saved.policy_id.value, saved.policy_name.value, saved.policy_version) == (
        DEFAULT_POLICY_ID.value,
        "default",
        1,
    )
    assert saved.plan_start is PlanStart.PENDING
    assert [op.value for op in saved.plan_operations()] == [o.operation for o in output.operations]
    assert output.recorded is True


def test_a_retry_with_the_same_id_replaces_the_pending_reconciliation(
    planner, tables_repo, catalog, now, reconciliations
):
    """A reconcile retried after it saved its reconciliation replaces it while its start is pending."""
    _table(tables_repo, now)
    _observe(catalog, now)
    _plan(planner, now, reconciliation_id="rc-00000000000000000000000abc")
    later = now + timedelta(seconds=30)
    retried = _plan(planner, later, reconciliation_id="rc-00000000000000000000000abc")
    (saved,) = reconciliations.list_all()
    assert (retried.recorded, saved.reconciled_at, saved.plan_start) == (True, later, PlanStart.PENDING)


def test_a_retry_of_a_pass_with_nothing_to_start_replaces_it(planner, tables_repo, catalog, now, reconciliations):
    """A reconcile with nothing to start, retried after it saved, replaces its reconciliation instead of failing."""
    _table(tables_repo, now)
    _plan(planner, now, reconciliation_id="rc-00000000000000000000000abd")
    later = now + timedelta(seconds=30)
    retried = _plan(planner, later, reconciliation_id="rc-00000000000000000000000abd")
    (saved,) = reconciliations.list_all()
    assert (retried.status, retried.reason, retried.recorded) == ("skip", "not_found", True)
    assert (saved.reconciled_at, saved.skip_reason, saved.plan_start) == (
        later,
        "not_found",
        PlanStart.NOTHING_TO_START,
    )


def test_a_purge_failure_does_not_fail_the_pass(
    planner, tables_repo, catalog, now, reconciliations, monkeypatch, caplog
):
    """A purge of expired reconciliations that fails is logged; the pass is saved and its plan returned."""

    def _database_gone(_table_uuid, _cutoff):
        msg = "database gone"
        raise RuntimeError(msg)

    monkeypatch.setattr(reconciliations, "delete_expired", _database_gone)
    _table(tables_repo, now)
    _observe(catalog, now)
    with caplog.at_level("WARNING"):
        output = _plan(planner, now, reconciliation_id="rc-00000000000000000000000abe")
    (saved,) = reconciliations.list_all()
    assert (saved.id.value, saved.plan_start) == ("rc-00000000000000000000000abe", PlanStart.PENDING)
    assert output.recorded is True
    assert [o.operation for o in output.operations] == [op.value for op in saved.plan_operations()]
    assert any(
        "u-1" in record.getMessage() and "database gone" in record.getMessage()
        for record in caplog.records
        if record.levelname == "WARNING"
    )


def test_an_unknown_table_is_not_recorded(planner, now, reconciliations):
    """A table maintenance does not know is never recorded."""
    assert _plan(planner, now, uuid="missing").recorded is False
    assert reconciliations.list_all() == []


def test_an_unknown_wake_reason_is_refused(planner, tables_repo, catalog, now, reconciliations):
    """A wake reason the reconciliation does not know is refused, and nothing is saved."""
    _table(tables_repo, now)
    _observe(catalog, now)
    with pytest.raises(ValidationError):
        planner.execute(
            ReconcileTableUseCaseInput(
                reconciliation_id=next(_IDS), table_uuid="u-1", now=now, wake_reasons={"bogus": 1}
            )
        )
    assert reconciliations.list_all() == []


def test_an_empty_manual_request_is_refused(planner, tables_repo, catalog, now, reconciliations):
    """A manual run that requests no operation is refused before anything is read or saved."""
    _table(tables_repo, now)
    _observe(catalog, now)
    with pytest.raises(ValidationError, match="must not be empty"):
        _plan(planner, now, [])
    assert reconciliations.list_all() == []


def test_a_pass_that_lifts_no_mark_does_not_move_the_tables_version(planner, tables_repo, catalog, now):
    """A pass that moves the last commit but lifts no mark leaves the version as it was."""
    _table(tables_repo, now)
    _three_regions(catalog, now)
    _plan(planner, now)
    stored = tables_repo.get(TableId("u-1"))
    assert (stored.version, stored.last_committed_at is not None) == (1, True)


def test_a_pass_that_lifts_a_mark_saves_the_table_with_its_version(planner, tables_repo, catalog, policies, now):
    """A pass that lifts a mark set under another policy saves the table once, moving its version on."""
    table = _table(tables_repo, now)
    _observe(catalog, now)
    _mark_under_current_policy(planner, table, tables_repo, now)
    _use_policy(policies, now, DEFAULT)
    before = tables_repo.get(TableId("u-1")).version
    _plan(planner, now)
    stored = tables_repo.get(TableId("u-1"))
    assert (stored.version, stored.operation_state(OPS.REWRITE_DATA_FILES).attention) == (before + 1, None)


def test_reconcile_still_writes_the_last_commit_narrowly(planner, tables_repo, catalog, now):
    """The newest commit the pass observed is written alone, without moving the table's version."""
    _table(tables_repo, now)
    _observe(catalog, now)
    _plan(planner, now)
    newest = now - timedelta(days=10, minutes=1)
    assert tables_repo.commit_writes == [("u-1", newest)]
    assert (tables_repo.get(TableId("u-1")).last_committed_at, tables_repo.get(TableId("u-1")).version) == (newest, 1)


def test_each_save_purges_the_tables_expired_reconciliations(planner, tables_repo, catalog, now, reconciliations):
    """A save deletes this table's reconciliations older than the default one day, and leaves other tables' alone."""
    saved_reconciliation(
        reconciliations,
        reconciliation_id="rc-00000000000000000000000ex1",
        table_uuid="u-1",
        reconciled_at=now - timedelta(hours=25),
        run_ids={},
    )
    saved_reconciliation(
        reconciliations,
        reconciliation_id="rc-00000000000000000000000ke2",
        table_uuid="u-1",
        reconciled_at=now - timedelta(hours=23),
        run_ids={},
    )
    saved_reconciliation(
        reconciliations,
        reconciliation_id="rc-00000000000000000000000tt3",
        table_uuid="u-2",
        reconciled_at=now - timedelta(days=40),
        run_ids={},
    )
    _table(tables_repo, now)
    _observe(catalog, now)
    _plan(planner, now)
    remaining = {r.id.value for r in reconciliations.list_all()}
    assert "rc-00000000000000000000000ex1" not in remaining
    assert {"rc-00000000000000000000000ke2", "rc-00000000000000000000000tt3"} <= remaining
    assert len(remaining) == 3
