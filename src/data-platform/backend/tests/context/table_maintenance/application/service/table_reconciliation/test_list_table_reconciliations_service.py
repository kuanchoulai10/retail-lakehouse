"""Test the ListTableReconciliationsService."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from context.table_maintenance.application.domain.model.shared import (
    AssessmentReason,
    DriftedPartition,
    MaintenanceOperation,
    TableId,
    TableMaintenancePolicyId,
    TableReconciliationId,
)
from context.table_maintenance.application.domain.model.table_maintenance_policy import (
    DEFAULT_POLICY_ID,
    MaintenancePolicyContent,
    TableMaintenancePolicy,
    TableMaintenancePolicyName,
)
from context.table_maintenance.application.domain.model.table_reconciliation import (
    MaintenanceRunAssessment,
    ReconciliationOutcome,
    TableReconciliation,
    WakeReason,
)
from context.table_maintenance.application.port.inbound.table_reconciliation import (
    ListTableReconciliationsUseCaseInput,
    ListTableReconciliationsUseCaseOutput,
)
from context.table_maintenance.application.service.table_reconciliation import (
    ListTableReconciliationsService,
)
from tests.context.table_maintenance.fakes.in_memory_table_maintenance_policies_repo import (
    InMemoryTableMaintenancePoliciesRepo,
)
from tests.context.table_maintenance.fakes.in_memory_table_reconciliations_repo import (
    InMemoryTableReconciliationsRepo,
)
from tests.context.table_maintenance.fakes.saved_reconciliation import saved_reconciliation

RUN_1 = "mr-00000000000000000000000001"
REC_1 = "rc-00000000000000000000000001"
RUN_2 = "mr-00000000000000000000000002"

NOW = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


def test_maps_a_recorded_reconciliation_to_plain_items() -> None:
    """Enums become strings, measurements carry met, each assessment's run_id is a string."""
    repo = InMemoryTableReconciliationsRepo()
    saved_reconciliation(repo)

    output = ListTableReconciliationsService(repo, InMemoryTableMaintenancePoliciesRepo()).execute(
        ListTableReconciliationsUseCaseInput(table_uuid="table-1")
    )

    (item,) = output.items
    assert (item.reconciliation_id, item.outcome) == (REC_1, "planned")
    assert item.wake_reasons == {"schedule": 1}
    assert item.plan_start == "started"
    assessment = item.assessments[0]
    assert (assessment.operation, assessment.reason, assessment.due, assessment.run_id) == (
        "rewrite_data_files",
        "drifted",
        True,
        RUN_1,
    )
    assert [(m.key, m.met) for m in assessment.measurements] == [("small_files", True), ("data_bytes", None)]


def test_list_shows_the_run_of_each_assessment() -> None:
    """Each due assessment of a started plan lists its own run; one that is not due lists none."""
    repo = InMemoryTableReconciliationsRepo()
    assessments = (
        _assessment(MaintenanceOperation.REWRITE_DATA_FILES, AssessmentReason.DRIFTED),
        _assessment(MaintenanceOperation.REWRITE_MANIFESTS, AssessmentReason.AT_DESIRED_STATE),
        _assessment(MaintenanceOperation.EXPIRE_SNAPSHOTS, AssessmentReason.DRIFTED),
    )
    saved_reconciliation(
        repo, assessments=assessments, run_ids={"rewrite_data_files": RUN_1, "expire_snapshots": RUN_2}
    )

    (item,) = (
        ListTableReconciliationsService(repo, InMemoryTableMaintenancePoliciesRepo())
        .execute(ListTableReconciliationsUseCaseInput(table_uuid="table-1"))
        .items
    )

    assert [(a.operation, a.run_id) for a in item.assessments] == [
        ("rewrite_data_files", RUN_1),
        ("rewrite_manifests", None),
        ("expire_snapshots", RUN_2),
    ]
    assert not hasattr(item, "run_id")


def test_reconciliation_record_points_at_the_policy_id_and_lists_its_name() -> None:
    """A record keeps the policy's id; the listing names that policy by its id and its current name."""
    repo, policies = InMemoryTableReconciliationsRepo(), InMemoryTableMaintenancePoliciesRepo()
    nightly = TableMaintenancePolicy.create(
        TableMaintenancePolicyName(value="nightly"), MaintenancePolicyContent.platform_default(), NOW
    )
    policies.create(nightly)
    saved_reconciliation(repo, policy_id=nightly.id.value, policy_name="nightly", policy_version=4)

    (item,) = (
        ListTableReconciliationsService(repo, policies)
        .execute(ListTableReconciliationsUseCaseInput(table_uuid="table-1"))
        .items
    )

    assert repo.list_all()[0].policy_id == nightly.id
    assert (item.policy_id, item.policy_name, item.policy_version) == (nightly.id.value, "nightly", 4)
    assert item.policy_deleted is False


def test_reconciliation_keeps_the_policy_name_after_the_policy_is_deleted() -> None:
    """A record keeps the name its policy had when it was written, so it still reads after the delete."""
    repo, policies = InMemoryTableReconciliationsRepo(), InMemoryTableMaintenancePoliciesRepo()
    nightly = TableMaintenancePolicy.create(
        TableMaintenancePolicyName(value="nightly"), MaintenancePolicyContent.platform_default(), NOW
    )
    policies.create(nightly)
    saved_reconciliation(repo, policy_id=nightly.id.value, policy_name="nightly", policy_version=4)
    policies.delete(nightly.id)

    (item,) = (
        ListTableReconciliationsService(repo, policies)
        .execute(ListTableReconciliationsUseCaseInput(table_uuid="table-1"))
        .items
    )

    assert (item.policy_id, item.policy_name, item.policy_version) == (nightly.id.value, "nightly", 4)
    assert item.policy_deleted is True


def test_a_reconciliation_under_a_live_policy_lists_its_current_name() -> None:
    """The name kept on the record is only a fallback: a policy that still exists is named as it is now."""
    repo, policies = InMemoryTableReconciliationsRepo(), InMemoryTableMaintenancePoliciesRepo()
    policy_id = TableMaintenancePolicyId.new()
    policies.create(
        TableMaintenancePolicy(
            id=policy_id,
            name=TableMaintenancePolicyName(value="nightly-v2"),
            content=MaintenancePolicyContent.platform_default(),
            version=1,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    saved_reconciliation(repo, policy_id=policy_id.value, policy_name="nightly")

    (item,) = (
        ListTableReconciliationsService(repo, policies)
        .execute(ListTableReconciliationsUseCaseInput(table_uuid="table-1"))
        .items
    )

    assert (item.policy_name, item.policy_deleted) == ("nightly-v2", False)


def test_before_and_limit_are_passed_to_the_repo() -> None:
    """The cursor and the page size reach the repository."""
    repo = InMemoryTableReconciliationsRepo()
    older, newer = TableReconciliationId.new().value, TableReconciliationId.new().value
    saved_reconciliation(
        repo, reconciliation_id=older, reconciled_at=NOW - timedelta(hours=1), run_ids={"rewrite_data_files": RUN_1}
    )
    saved_reconciliation(repo, reconciliation_id=newer, reconciled_at=NOW, run_ids={"rewrite_data_files": RUN_2})

    output = ListTableReconciliationsService(repo, InMemoryTableMaintenancePoliciesRepo()).execute(
        ListTableReconciliationsUseCaseInput(table_uuid="table-1", before=NOW, limit=1)
    )

    assert [i.reconciliation_id for i in output.items] == [older]


def _assessment(operation: MaintenanceOperation, reason: AssessmentReason) -> MaintenanceRunAssessment:
    return MaintenanceRunAssessment(operation=operation, reason=reason)


def _listed(repo: InMemoryTableReconciliationsRepo) -> ListTableReconciliationsUseCaseOutput.TableReconciliation:
    (item,) = (
        ListTableReconciliationsService(repo, InMemoryTableMaintenancePoliciesRepo())
        .execute(ListTableReconciliationsUseCaseInput(table_uuid="table-1"))
        .items
    )
    return item


def _plan_start_and_runs(repo: InMemoryTableReconciliationsRepo) -> tuple[str, list[str | None]]:
    item = _listed(repo)
    return item.plan_start, [a.run_id for a in item.assessments]


def _pending_reconciliation() -> TableReconciliation:
    return TableReconciliation.record(
        id=TableReconciliationId(REC_1),
        table_uuid=TableId("table-1"),
        reconciled_at=NOW,
        wake_reasons={WakeReason.SCHEDULE: 1},
        dry_run=False,
        outcome=ReconciliationOutcome.PLANNED,
        skip_reason=None,
        assessments=(
            MaintenanceRunAssessment(
                operation=MaintenanceOperation.REWRITE_DATA_FILES, reason=AssessmentReason.DRIFTED
            ),
        ),
        drifted_partitions=(),
        policy_id=DEFAULT_POLICY_ID,
        policy_name=TableMaintenancePolicyName(value="default"),
        policy_version=1,
        policy_target=None,
    )


def test_a_reconciliation_lists_its_plan_start_and_runs_only_when_started() -> None:
    """The plan start is listed as recorded; only a started plan lists the runs of its due assessments."""
    started, failed, dry = (InMemoryTableReconciliationsRepo() for _ in range(3))
    saved_reconciliation(started)
    saved_reconciliation(failed, run_ids={}, start_failed=True)
    saved_reconciliation(dry, run_ids={}, dry_run=True)

    assert _plan_start_and_runs(started) == ("started", [RUN_1])
    assert _plan_start_and_runs(failed) == ("start_failed", [None])
    assert _plan_start_and_runs(dry) == ("nothing_to_start", [None])


def test_a_pending_or_unstarted_plan_lists_without_a_run() -> None:
    """A plan not started yet lists pending; a plan given up before its start lists not started."""
    pending, given_up = InMemoryTableReconciliationsRepo(), InMemoryTableReconciliationsRepo()
    pending.save(_pending_reconciliation())
    unstarted = _pending_reconciliation()
    unstarted.record_not_started()
    given_up.save(unstarted)

    assert _plan_start_and_runs(pending) == ("pending", [None])
    assert _plan_start_and_runs(given_up) == ("not_started", [None])


@pytest.mark.parametrize(
    "reason",
    [
        "at_desired_state",
        "in_run_cooldown",
        "in_failure_backoff",
        "not_in_policy",
        "not_requested",
        "needs_manual_intervention",
        "waiting_for_writes",
    ],
)
def test_an_assessment_that_is_not_due_lists_its_reason(reason: str) -> None:
    """Each reason that is not due is listed as itself, not due."""
    repo = InMemoryTableReconciliationsRepo()
    saved_reconciliation(
        repo, assessments=(_assessment(MaintenanceOperation.REWRITE_MANIFESTS, AssessmentReason(reason)),), run_ids={}
    )

    (assessment,) = _listed(repo).assessments

    assert (assessment.operation, assessment.reason, assessment.due, assessment.run_id) == (
        "rewrite_manifests",
        reason,
        False,
        None,
    )


def test_an_assessment_lists_its_evidence() -> None:
    """The last run, failed runs, next eligible time, latest write and intervention reason are listed as recorded."""
    last_run, written = NOW - timedelta(hours=1), NOW - timedelta(minutes=3)
    repo = InMemoryTableReconciliationsRepo()
    saved_reconciliation(
        repo,
        assessments=(
            MaintenanceRunAssessment(
                operation=MaintenanceOperation.REWRITE_DATA_FILES,
                reason=AssessmentReason.WAITING_FOR_WRITES,
                next_eligible_at=NOW + timedelta(minutes=2),
                last_written_at=written,
            ),
            MaintenanceRunAssessment(
                operation=MaintenanceOperation.REWRITE_MANIFESTS,
                reason=AssessmentReason.IN_FAILURE_BACKOFF,
                next_eligible_at=NOW + timedelta(hours=3),
                last_run_at=last_run,
                consecutive_failures=2,
            ),
            MaintenanceRunAssessment(
                operation=MaintenanceOperation.EXPIRE_SNAPSHOTS,
                reason=AssessmentReason.NEEDS_MANUAL_INTERVENTION,
                intervention_reason="out of memory at size L",
            ),
        ),
        run_ids={},
    )

    waiting, backoff, intervention = _listed(repo).assessments

    assert (waiting.next_eligible_at, waiting.last_written_at) == (NOW + timedelta(minutes=2), written)
    assert (backoff.last_run_at, backoff.consecutive_failures, backoff.next_eligible_at) == (
        last_run,
        2,
        NOW + timedelta(hours=3),
    )
    assert (intervention.intervention_reason, intervention.last_run_at) == ("out of memory at size L", None)


def test_a_reconciliation_lists_its_drifted_partitions() -> None:
    """Each drifted partition is listed with its spec id, its values and since when it drifted."""
    repo = InMemoryTableReconciliationsRepo()
    saved_reconciliation(
        repo,
        drifted_partitions=(
            DriftedPartition(spec_id=0, values=("eu", 20412), since=NOW - timedelta(days=1)),
            DriftedPartition(spec_id=2, values=(None,), since=NOW),
        ),
    )

    assert [(p.spec_id, p.values, p.since) for p in _listed(repo).drifted_partitions] == [
        (0, ("eu", 20412), NOW - timedelta(days=1)),
        (2, (None,), NOW),
    ]
