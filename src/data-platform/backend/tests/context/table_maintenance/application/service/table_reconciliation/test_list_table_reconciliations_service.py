"""Test the ListTableReconciliationsService."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from context.table_maintenance.application.domain.model.shared import (
    AssessmentReason,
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
    """Enums become strings, measurements carry met, each operation's run_id is a string."""
    repo = InMemoryTableReconciliationsRepo()
    saved_reconciliation(repo)

    output = ListTableReconciliationsService(repo, InMemoryTableMaintenancePoliciesRepo()).execute(
        ListTableReconciliationsUseCaseInput(table_uuid="table-1")
    )

    (item,) = output.items
    assert (item.reconciliation_id, item.outcome) == (REC_1, "planned")
    assert item.wake_reasons == {"schedule": 1}
    operation = item.operations[0]
    assert (operation.operation, operation.result, operation.run_id) == ("rewrite_data_files", "started", RUN_1)
    assert [(m.key, m.met) for m in operation.measurements] == [("small_files", True), ("data_bytes", None)]


def test_list_shows_the_run_of_each_operation() -> None:
    """Each started operation lists its own run; an operation that did not start lists none."""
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

    assert [(o.operation, o.run_id) for o in item.operations] == [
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


def _listed_results(repo: InMemoryTableReconciliationsRepo) -> list[tuple[str, str, str | None]]:
    (item,) = (
        ListTableReconciliationsService(repo, InMemoryTableMaintenancePoliciesRepo())
        .execute(ListTableReconciliationsUseCaseInput(table_uuid="table-1"))
        .items
    )
    return [(o.operation, o.result, o.run_id) for o in item.operations]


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


def test_a_due_assessment_lists_the_result_of_its_plan_start() -> None:
    """A due assessment reads as started, start failed or would start, from the reconciliation's plan start."""
    started, failed, dry = (InMemoryTableReconciliationsRepo() for _ in range(3))
    saved_reconciliation(started)
    saved_reconciliation(failed, run_ids={}, start_failed=True)
    saved_reconciliation(dry, run_ids={}, dry_run=True)

    assert _listed_results(started) == [("rewrite_data_files", "started", RUN_1)]
    assert _listed_results(failed) == [("rewrite_data_files", "start_failed", None)]
    assert _listed_results(dry) == [("rewrite_data_files", "would_start", None)]


def test_a_due_assessment_of_a_pending_or_unstarted_plan_lists_without_a_run() -> None:
    """A plan not started yet reads as would start; a plan given up before its start reads as start failed."""
    pending, given_up = InMemoryTableReconciliationsRepo(), InMemoryTableReconciliationsRepo()
    pending.save(_pending_reconciliation())
    unstarted = _pending_reconciliation()
    unstarted.record_not_started()
    given_up.save(unstarted)

    assert _listed_results(pending) == [("rewrite_data_files", "would_start", None)]
    assert _listed_results(given_up) == [("rewrite_data_files", "start_failed", None)]


@pytest.mark.parametrize(
    ("reason", "result"),
    [
        ("at_desired_state", "not_needed"),
        ("in_run_cooldown", "cooling_down"),
        ("in_failure_backoff", "cooling_down"),
        ("not_in_policy", "off"),
        ("not_requested", "not_checked"),
        ("needs_manual_intervention", "needs_attention"),
        ("waiting_for_writes", "waiting_for_writes"),
    ],
)
def test_an_assessment_that_is_not_due_lists_its_old_result(reason: str, result: str) -> None:
    """Each reason that is not due reads as the result the console shows for it."""
    repo = InMemoryTableReconciliationsRepo()
    assessment = _assessment(MaintenanceOperation.REWRITE_MANIFESTS, AssessmentReason(reason))
    saved_reconciliation(repo, assessments=(assessment,), run_ids={})

    assert _listed_results(repo) == [("rewrite_manifests", result, None)]
