"""Test the RecordReconciliationStartService."""

from __future__ import annotations

from typing import Literal

import pytest

from context.table_maintenance.application.domain.model.shared import (
    AssessmentReason,
    MaintenanceOperation,
    TableMaintenanceRunId,
    TableReconciliationId,
)
from context.table_maintenance.application.domain.model.table_reconciliation import (
    MaintenanceRunAssessment,
    PlanStart,
)
from context.table_maintenance.application.exceptions import ConflictError, NotFoundError, ValidationError
from context.table_maintenance.application.port.inbound.table_reconciliation import (
    RecordReconciliationStartUseCaseInput,
)
from context.table_maintenance.application.service.table_reconciliation import (
    RecordReconciliationStartService,
)
from tests.context.table_maintenance.fakes.in_memory_table_reconciliations_repo import (
    InMemoryTableReconciliationsRepo,
)
from tests.context.table_maintenance.fakes.saved_reconciliation import saved_reconciliation

REC_1 = "rc-00000000000000000000000001"
UNKNOWN = "rc-00000000000000000000000009"
RUN_1 = "mr-00000000000000000000000001"
RUN_2 = "mr-00000000000000000000000002"


@pytest.fixture
def repo() -> InMemoryTableReconciliationsRepo:
    """Provide a repo holding a pending reconciliation that planned a compaction and a snapshot expiry."""
    repo = InMemoryTableReconciliationsRepo()
    saved_reconciliation(
        repo,
        assessments=(
            MaintenanceRunAssessment(
                operation=MaintenanceOperation.REWRITE_DATA_FILES, reason=AssessmentReason.DRIFTED
            ),
            MaintenanceRunAssessment(
                operation=MaintenanceOperation.REWRITE_MANIFESTS, reason=AssessmentReason.AT_DESIRED_STATE
            ),
            MaintenanceRunAssessment(operation=MaintenanceOperation.EXPIRE_SNAPSHOTS, reason=AssessmentReason.DRIFTED),
        ),
        run_ids={},
    )
    return repo


@pytest.fixture
def service(repo: InMemoryTableReconciliationsRepo) -> RecordReconciliationStartService:
    """Provide the service under test."""
    return RecordReconciliationStartService(repo)


Start = Literal["started", "start_failed", "not_started"]


def _record(service: RecordReconciliationStartService, start: Start, run_ids: dict[str, str] | None = None) -> bool:
    return service.execute(
        RecordReconciliationStartUseCaseInput(reconciliation_id=REC_1, start=start, run_ids=run_ids or {})
    ).recorded


def _stored(repo: InMemoryTableReconciliationsRepo):
    stored = repo.get(TableReconciliationId(REC_1))
    assert stored is not None
    return stored


RUNS = {"rewrite_data_files": RUN_1, "expire_snapshots": RUN_2}


def test_started_records_the_run_ids(
    service: RecordReconciliationStartService, repo: InMemoryTableReconciliationsRepo
) -> None:
    """A started plan is saved started, with the run of each planned operation."""
    assert _record(service, "started", RUNS) is True
    stored = _stored(repo)
    assert stored.plan_start is PlanStart.STARTED
    assert stored.run_ids == {
        MaintenanceOperation.REWRITE_DATA_FILES: TableMaintenanceRunId(RUN_1),
        MaintenanceOperation.EXPIRE_SNAPSHOTS: TableMaintenanceRunId(RUN_2),
    }


def test_start_failed_is_recorded(
    service: RecordReconciliationStartService, repo: InMemoryTableReconciliationsRepo
) -> None:
    """A plan whose runs could not start is saved start failed, with no run."""
    assert _record(service, "start_failed") is True
    assert (_stored(repo).plan_start, _stored(repo).run_ids) == (PlanStart.START_FAILED, {})


def test_not_started_is_recorded(
    service: RecordReconciliationStartService, repo: InMemoryTableReconciliationsRepo
) -> None:
    """A plan given up before its start is saved not started, with no run."""
    assert _record(service, "not_started") is True
    assert (_stored(repo).plan_start, _stored(repo).run_ids) == (PlanStart.NOT_STARTED, {})


def test_a_repeat_with_the_same_run_ids_records_nothing(
    service: RecordReconciliationStartService, repo: InMemoryTableReconciliationsRepo
) -> None:
    """A retried record with the same runs succeeds and changes nothing."""
    _record(service, "started", RUNS)
    saved = _stored(repo)
    assert _record(service, "started", RUNS) is False
    assert _stored(repo) == saved
    assert (_stored(repo).plan_start, dict(_stored(repo).run_ids)) == (PlanStart.STARTED, dict(saved.run_ids))


def test_an_unknown_reconciliation_is_not_found(service: RecordReconciliationStartService) -> None:
    """A start recorded for a reconciliation nothing saved is NotFoundError."""
    with pytest.raises(NotFoundError):
        service.execute(RecordReconciliationStartUseCaseInput(reconciliation_id=UNKNOWN, start="not_started"))


def test_a_different_start_after_a_recorded_one_is_a_conflict(
    service: RecordReconciliationStartService, repo: InMemoryTableReconciliationsRepo
) -> None:
    """Once a start is recorded, another start (or the same start with other runs) is a conflict."""
    _record(service, "started", RUNS)
    with pytest.raises(ConflictError):
        _record(service, "start_failed")
    with pytest.raises(ConflictError):
        _record(service, "started", {"rewrite_data_files": RUN_2, "expire_snapshots": RUN_1})
    assert _stored(repo).plan_start is PlanStart.STARTED


def test_runs_that_are_not_the_plans_are_refused(
    service: RecordReconciliationStartService, repo: InMemoryTableReconciliationsRepo
) -> None:
    """A start must name one run per planned operation: a missing, extra or unknown operation is refused."""
    for run_ids in (
        {"rewrite_data_files": RUN_1},
        {**RUNS, "rewrite_manifests": "mr-00000000000000000000000003"},
        {"defragment": RUN_1},
        {"rewrite_data_files": "not-a-run", "expire_snapshots": RUN_2},
    ):
        with pytest.raises(ValidationError):
            _record(service, "started", run_ids)
    assert _stored(repo).plan_start is PlanStart.PENDING


def test_a_start_of_a_reconciliation_with_nothing_to_start_is_a_conflict() -> None:
    """A reconciliation with an empty plan has nothing to start: recording a start for it is a conflict."""
    repo = InMemoryTableReconciliationsRepo()
    saved_reconciliation(repo, skip_reason="unmanaged", run_ids={})
    with pytest.raises(ConflictError):
        RecordReconciliationStartService(repo).execute(
            RecordReconciliationStartUseCaseInput(reconciliation_id=REC_1, start="not_started")
        )


def test_runs_with_a_start_that_did_not_start_them_are_refused(
    service: RecordReconciliationStartService, repo: InMemoryTableReconciliationsRepo
) -> None:
    """A failed or given-up start started no run, so runs given with it are refused."""
    for start in ("start_failed", "not_started"):
        with pytest.raises(ValidationError):
            _record(service, start, RUNS)
    assert _stored(repo).plan_start is PlanStart.PENDING
