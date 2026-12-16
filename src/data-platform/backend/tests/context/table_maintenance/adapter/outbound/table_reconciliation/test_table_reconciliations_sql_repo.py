"""Test the repositories of the TableReconciliation aggregate."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from context.table_maintenance.adapter.outbound.table_reconciliation.sql import (
    TableReconciliationsSqlRepo,
)
from context.table_maintenance.application.domain.model.shared import (
    AssessmentReason,
    DriftedPartition,
    Measurement,
    MeasurementComparison,
    MeasurementUnit,
    PolicyTarget,
    PolicyTargetType,
    TableId,
    TableMaintenancePolicyId,
    TableMaintenanceRunId,
    TableReconciliationId,
)
from context.table_maintenance.application.domain.model.shared import (
    MaintenanceOperation as Op,
)
from context.table_maintenance.application.domain.model.table_maintenance_policy import (
    DEFAULT_POLICY_ID,
    TableMaintenancePolicyName,
)
from context.table_maintenance.application.domain.model.table_reconciliation import (
    MaintenanceRunAssessment,
    PlanStart,
    ReconciliationOutcome,
    TableReconciliation,
    WakeReason,
)
from context.table_maintenance.application.exceptions import ConflictError
from tests.context.table_maintenance.fakes.in_memory_table_reconciliations_repo import (
    InMemoryTableReconciliationsRepo,
)
from tests.context.table_maintenance.numbered_id import numbered_id

if TYPE_CHECKING:
    from sqlalchemy import Engine

    from context.table_maintenance.application.port.outbound.table_reconciliation import (
        TableReconciliationsRepo,
    )

RUN_1 = TableMaintenanceRunId("mr-00000000000000000000000001")
RUN_2 = TableMaintenanceRunId("mr-00000000000000000000000002")
NIGHTLY = TableMaintenancePolicyId(numbered_id("mp", 4))
DEFAULT_NAME = TableMaintenancePolicyName(value="default")
NOW = datetime(2026, 11, 10, 12, tzinfo=UTC)


def _rc(number: int) -> str:
    return numbered_id("rc", number)


def _rec(
    rec_id: str,
    table: str = "u1",
    at: datetime = NOW,
    assessments: tuple[MaintenanceRunAssessment, ...] = (),
) -> TableReconciliation:
    return TableReconciliation.record(
        id=TableReconciliationId(rec_id),
        table_uuid=TableId(table),
        reconciled_at=at,
        wake_reasons={WakeReason.SCHEDULE: 2, WakeReason.CATALOG_COMMIT: 1},
        dry_run=False,
        outcome=ReconciliationOutcome.PLANNED,
        skip_reason=None,
        assessments=assessments,
        drifted_partitions=(),
        policy_id=DEFAULT_POLICY_ID,
        policy_name=DEFAULT_NAME,
        policy_version=1,
        policy_target=None,
    )


def _pending(rec_id: str) -> TableReconciliation:
    return _rec(
        rec_id, assessments=(MaintenanceRunAssessment(operation=Op.EXPIRE_SNAPSHOTS, reason=AssessmentReason.DRIFTED),)
    )


@pytest.fixture(params=["sql", "memory"])
def repo(request: pytest.FixtureRequest, engine: Engine) -> TableReconciliationsRepo:
    """Provide each repository implementation."""
    if request.param == "sql":
        return TableReconciliationsSqlRepo(engine)
    return InMemoryTableReconciliationsRepo()


def test_every_field_round_trips(repo: TableReconciliationsRepo):
    """A stored reconciliation loads back with its assessments and evidence, drifted partitions, plan start and runs."""
    rec = TableReconciliation.record(
        id=TableReconciliationId(_rc(1)),
        table_uuid=TableId("u1"),
        reconciled_at=NOW,
        wake_reasons={WakeReason.SCHEDULE: 2, WakeReason.TABLE_MANAGED: 1},
        dry_run=False,
        outcome=ReconciliationOutcome.PLANNED,
        skip_reason=None,
        assessments=(
            MaintenanceRunAssessment(
                operation=Op.REWRITE_DATA_FILES,
                reason=AssessmentReason.DRIFTED,
                measurements=(
                    Measurement(
                        key="small_files",
                        observed=30,
                        unit=MeasurementUnit.COUNT,
                        threshold=10,
                        comparison=MeasurementComparison.AT_LEAST,
                    ),
                    Measurement(key="total_bytes", observed=5000, unit=MeasurementUnit.BYTES),
                ),
                last_run_at=NOW - timedelta(days=1),
            ),
            MaintenanceRunAssessment(
                operation=Op.REWRITE_MANIFESTS,
                reason=AssessmentReason.WAITING_FOR_WRITES,
                next_eligible_at=NOW + timedelta(minutes=2),
                last_written_at=NOW - timedelta(seconds=30),
            ),
            MaintenanceRunAssessment(
                operation=Op.EXPIRE_SNAPSHOTS,
                reason=AssessmentReason.IN_FAILURE_BACKOFF,
                measurements=(
                    Measurement(
                        key="age",
                        observed=60,
                        unit=MeasurementUnit.SECONDS,
                        threshold=3600,
                        comparison=MeasurementComparison.AT_MOST,
                    ),
                ),
                next_eligible_at=NOW + timedelta(hours=1),
                last_run_at=NOW - timedelta(minutes=5),
                consecutive_failures=2,
            ),
            MaintenanceRunAssessment(
                operation=Op.REMOVE_ORPHAN_FILES,
                reason=AssessmentReason.NEEDS_MANUAL_INTERVENTION,
                intervention_reason="the job ran out of memory",
            ),
        ),
        drifted_partitions=(
            DriftedPartition(spec_id=1, values=("2026-11-10", 3, None), since=NOW - timedelta(hours=2)),
            DriftedPartition(spec_id=0, values=(True, 1.5, -7), since=NOW - timedelta(days=1)),
        ),
        policy_id=NIGHTLY,
        policy_name=TableMaintenancePolicyName(value="nightly"),
        policy_version=4,
        policy_target=PolicyTarget(type=PolicyTargetType.TABLE, path=("prod", "sales", "orders"), table_uuid="u1"),
    )
    rec.record_start({Op.REWRITE_DATA_FILES: RUN_1})
    repo.save(rec)

    loaded = repo.get(TableReconciliationId(_rc(1)))

    assert loaded is not None
    assert loaded.model_dump() == rec.model_dump()
    assert loaded.assessments == rec.assessments
    assert loaded.drifted_partitions == rec.drifted_partitions
    assert [type(v) for v in loaded.drifted_partitions[1].values] == [bool, float, int]
    assert loaded.drifted_partitions[0].values[2] is None
    assert (loaded.plan_start, loaded.run_ids) == (PlanStart.STARTED, {Op.REWRITE_DATA_FILES: RUN_1})
    assert loaded.assessments[0].measurements[1].met is None
    assert (loaded.policy_id, loaded.policy_name.value, loaded.policy_version) == (NIGHTLY, "nightly", 4)
    assert loaded.policy_target == rec.policy_target
    assert loaded.wake_reasons == {WakeReason.SCHEDULE: 2, WakeReason.TABLE_MANAGED: 1}


@pytest.mark.parametrize("plan_start", [PlanStart.START_FAILED, PlanStart.NOT_STARTED, PlanStart.PENDING])
def test_each_plan_start_round_trips(repo: TableReconciliationsRepo, plan_start: PlanStart):
    """A plan start that is not started loads back with no runs."""
    rec = _pending(_rc(4))
    if plan_start is PlanStart.START_FAILED:
        rec.record_start_failed()
    elif plan_start is PlanStart.NOT_STARTED:
        rec.record_not_started()
    repo.save(rec)

    loaded = repo.get(TableReconciliationId(_rc(4)))

    assert loaded is not None
    assert (loaded.plan_start, loaded.run_ids) == (plan_start, {})


def test_skipped_round_trip(repo: TableReconciliationsRepo):
    """A skipped reconciliation keeps its skip reason and the drifted partitions it was given."""
    partition = DriftedPartition(spec_id=0, values=("a",), since=NOW - timedelta(hours=1))
    rec = TableReconciliation.record(
        id=TableReconciliationId(_rc(50)),
        table_uuid=TableId("u1"),
        reconciled_at=NOW,
        wake_reasons={WakeReason.POLICY_CHANGED: 1},
        dry_run=True,
        outcome=ReconciliationOutcome.SKIPPED,
        skip_reason="paused",
        assessments=(),
        drifted_partitions=(partition,),
        policy_id=DEFAULT_POLICY_ID,
        policy_name=DEFAULT_NAME,
        policy_version=1,
        policy_target=None,
    )
    repo.save(rec)
    loaded = repo.get(TableReconciliationId(_rc(50)))
    assert loaded is not None
    assert (loaded.skip_reason, loaded.assessments, loaded.plan_start) == ("paused", (), PlanStart.NOTHING_TO_START)
    assert loaded.drifted_partitions == (partition,)
    assert loaded.dry_run is True


def test_get_unknown_returns_none(repo: TableReconciliationsRepo):
    """An unknown id yields None."""
    assert repo.get(TableReconciliationId(_rc(999))) is None


def test_create_duplicate_id_conflicts(repo: TableReconciliationsRepo):
    """Creating the same id twice is a conflict."""
    repo.create(_rec(_rc(1)))
    with pytest.raises(ConflictError):
        repo.create(_rec(_rc(1)))


def test_save_inserts_a_new_reconciliation(repo: TableReconciliationsRepo):
    """Saving a reconciliation never stored inserts it."""
    rec = _pending(_rc(1))

    repo.save(rec)

    assert repo.get(TableReconciliationId(_rc(1))) == rec
    assert [r.id for r in repo.list_all()] == [rec.id]


@pytest.mark.parametrize("stored", [PlanStart.PENDING, PlanStart.NOTHING_TO_START])
def test_save_replaces_a_reconciliation_with_the_same_id_while_no_start_is_recorded(
    repo: TableReconciliationsRepo, stored: PlanStart
):
    """A retried save replaces the stored one while its start is pending or it has nothing to start."""
    first = _pending(_rc(1)) if stored is PlanStart.PENDING else _rec(_rc(1))
    repo.save(first)
    assert first.plan_start is stored
    again = _rec(
        _rc(1),
        at=NOW + timedelta(seconds=5),
        assessments=(MaintenanceRunAssessment(operation=Op.REWRITE_MANIFESTS, reason=AssessmentReason.DRIFTED),),
    )

    repo.save(again)

    loaded = repo.get(TableReconciliationId(_rc(1)))
    assert loaded is not None
    assert loaded.model_dump() == again.model_dump()
    assert len(repo.list_all()) == 1


def test_save_records_the_start_of_a_pending_reconciliation(repo: TableReconciliationsRepo):
    """A pending reconciliation saved again after its start keeps the runs it started."""
    rec = _pending(_rc(1))
    repo.save(rec)
    rec.record_start({Op.EXPIRE_SNAPSHOTS: RUN_2})

    repo.save(rec)

    loaded = repo.get(TableReconciliationId(_rc(1)))
    assert loaded is not None
    assert (loaded.plan_start, loaded.run_ids) == (PlanStart.STARTED, {Op.EXPIRE_SNAPSHOTS: RUN_2})


@pytest.mark.parametrize("stored", [PlanStart.STARTED, PlanStart.START_FAILED, PlanStart.NOT_STARTED])
def test_save_refuses_to_replace_a_reconciliation_whose_start_is_recorded(
    repo: TableReconciliationsRepo, stored: PlanStart
):
    """A reconciliation whose plan start is recorded is never replaced, and stays as it was."""
    first = _pending(_rc(1))
    if stored is PlanStart.STARTED:
        first.record_start({Op.EXPIRE_SNAPSHOTS: RUN_1})
    elif stored is PlanStart.START_FAILED:
        first.record_start_failed()
    else:
        first.record_not_started()
    repo.save(first)

    with pytest.raises(ConflictError, match=_rc(1)):
        repo.save(_pending(_rc(1)))

    loaded = repo.get(TableReconciliationId(_rc(1)))
    assert loaded is not None
    assert loaded.model_dump() == first.model_dump()
    assert loaded.plan_start is stored


def test_latest_for_returns_the_newest_reconciliation_of_the_table(repo: TableReconciliationsRepo):
    """The latest reconciliation of a table is the one reconciled last, whatever other tables hold."""
    repo.save(_rec(_rc(2), at=NOW + timedelta(minutes=5)))
    repo.save(_rec(_rc(1), at=NOW))
    repo.save(_rec(_rc(3), at=NOW - timedelta(minutes=5)))
    repo.save(_rec(_rc(9), table="u2", at=NOW + timedelta(hours=1)))

    latest = repo.latest_for(TableId("u1"))

    assert latest is not None
    assert latest.id.value == _rc(2)


def test_latest_for_breaks_a_tie_by_id(repo: TableReconciliationsRepo):
    """Two reconciliations of the same instant are ordered by id."""
    repo.save(_rec(_rc(7)))
    repo.save(_rec(_rc(8)))

    latest = repo.latest_for(TableId("u1"))

    assert latest is not None
    assert latest.id.value == _rc(8)


def test_latest_for_a_table_without_reconciliations_is_none(repo: TableReconciliationsRepo):
    """A table never reconciled has no latest reconciliation."""
    repo.save(_rec(_rc(1), table="u2"))

    assert repo.latest_for(TableId("u1")) is None


def test_delete_expired_keeps_the_latest_even_when_it_is_older_than_the_cutoff(repo: TableReconciliationsRepo):
    """The table's latest reconciliation survives retention, so its drifted partitions are not forgotten."""
    repo.save(_rec(_rc(1), at=NOW - timedelta(days=9)))
    repo.save(_rec(_rc(2), at=NOW - timedelta(days=8)))

    deleted = repo.delete_expired(TableId("u1"), NOW - timedelta(days=1))

    assert deleted == 1
    assert [r.id.value for r in repo.list_all()] == [_rc(2)]


def test_delete_expired_deletes_only_that_tables_older_reconciliations(repo: TableReconciliationsRepo):
    """Retention removes the table's reconciliations before the cutoff and leaves the rest."""
    repo.save(_rec(_rc(101), at=NOW - timedelta(days=40)))
    repo.save(_rec(_rc(104), at=NOW - timedelta(days=31)))
    repo.save(_rec(_rc(103), at=NOW))
    repo.save(_rec(_rc(105), at=NOW - timedelta(days=30)))
    repo.save(_rec(_rc(102), table="u2", at=NOW - timedelta(days=40)))

    deleted = repo.delete_expired(TableId("u1"), NOW - timedelta(days=30))

    assert deleted == 2
    assert repo.get(TableReconciliationId(_rc(101))) is None
    assert repo.get(TableReconciliationId(_rc(104))) is None
    assert repo.get(TableReconciliationId(_rc(103))) is not None
    assert repo.get(TableReconciliationId(_rc(105))) is not None
    assert repo.get(TableReconciliationId(_rc(102))) is not None


def test_delete_expired_on_a_table_without_reconciliations_deletes_nothing(repo: TableReconciliationsRepo):
    """A table with nothing recorded has nothing to expire."""
    repo.save(_rec(_rc(1), table="u2", at=NOW - timedelta(days=40)))

    assert repo.delete_expired(TableId("u1"), NOW) == 0
    assert repo.get(TableReconciliationId(_rc(1))) is not None


def test_list_by_table_newest_first_with_cursor(repo: TableReconciliationsRepo):
    """Pages run newest first and the cursor excludes the given instant."""
    for i in range(4):
        repo.save(_rec(_rc(i), at=NOW + timedelta(minutes=i)))
    repo.save(_rec(_rc(100), table="u2", at=NOW + timedelta(minutes=10)))
    page = repo.list_by_table(TableId("u1"))
    assert [r.id.value for r in page] == [_rc(3), _rc(2), _rc(1), _rc(0)]
    older = repo.list_by_table(TableId("u1"), before=NOW + timedelta(minutes=2))
    assert [r.id.value for r in older] == [_rc(1), _rc(0)]


def test_list_by_table_respects_limit(repo: TableReconciliationsRepo):
    """The limit caps the page."""
    for i in range(5):
        repo.save(_rec(_rc(i), at=NOW + timedelta(minutes=i)))
    assert [r.id.value for r in repo.list_by_table(TableId("u1"), limit=2)] == [_rc(4), _rc(3)]
