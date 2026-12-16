"""Tests for the TableReconciliation aggregate."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from base import InvariantViolation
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
    PlanStartAlreadyRecorded,
    ReconciliationOutcome,
    TableReconciliation,
    WakeReason,
)

RUN_1 = TableMaintenanceRunId("mr-00000000000000000000000001")
RUN_2 = TableMaintenanceRunId("mr-00000000000000000000000002")
REC_1 = "rc-00000000000000000000000001"
NIGHTLY = TableMaintenancePolicyId("mp-00000000000000000000000004")
DEFAULT_NAME = TableMaintenancePolicyName(value="default")

NOW = datetime(2026, 11, 10, 12, tzinfo=UTC)


def _assessment(op: Op, reason: AssessmentReason = AssessmentReason.AT_DESIRED_STATE) -> MaintenanceRunAssessment:
    return MaintenanceRunAssessment(
        operation=op,
        reason=reason,
        measurements=(
            Measurement(
                key="small_files",
                observed=3,
                unit=MeasurementUnit.COUNT,
                threshold=10,
                comparison=MeasurementComparison.AT_LEAST,
            ),
        ),
    )


def _due(op: Op) -> MaintenanceRunAssessment:
    return _assessment(op, AssessmentReason.DRIFTED)


def _record(**overrides):
    args = {
        "id": TableReconciliationId(REC_1),
        "table_uuid": TableId("t-1"),
        "reconciled_at": NOW,
        "wake_reasons": {WakeReason.SCHEDULE: 1},
        "dry_run": False,
        "outcome": ReconciliationOutcome.PLANNED,
        "skip_reason": None,
        "assessments": (_assessment(Op.EXPIRE_SNAPSHOTS),),
        "drifted_partitions": (),
        "policy_id": DEFAULT_POLICY_ID,
        "policy_name": DEFAULT_NAME,
        "policy_version": 3,
        "policy_target": None,
    }
    args.update(overrides)
    return TableReconciliation.record(**args)


def _pending() -> TableReconciliation:
    return _record(assessments=(_due(Op.REWRITE_DATA_FILES), _due(Op.EXPIRE_SNAPSHOTS)))


def test_record_rejects_empty_wake_reasons():
    """A reconciliation needs at least one wake reason."""
    with pytest.raises(InvariantViolation):
        _record(wake_reasons={})


def test_record_rejects_wake_reason_count_below_one():
    """Each wake reason must have been counted at least once."""
    with pytest.raises(InvariantViolation):
        _record(wake_reasons={WakeReason.SCHEDULE: 0})


def test_record_rejects_skipped_without_skip_reason():
    """A skipped reconciliation says why."""
    with pytest.raises(InvariantViolation):
        _record(outcome=ReconciliationOutcome.SKIPPED, skip_reason=None, assessments=())


def test_record_rejects_planned_with_skip_reason():
    """A planned reconciliation has no skip reason."""
    with pytest.raises(InvariantViolation):
        _record(skip_reason="paused")


def test_record_rejects_skipped_with_assessments():
    """A skipped reconciliation assessed nothing."""
    with pytest.raises(InvariantViolation):
        _record(outcome=ReconciliationOutcome.SKIPPED, skip_reason="paused")


def test_record_rejects_two_assessments_of_one_operation():
    """A reconciliation assesses each operation once."""
    with pytest.raises(InvariantViolation, match="one assessment per operation"):
        _record(assessments=(_assessment(Op.EXPIRE_SNAPSHOTS), _due(Op.EXPIRE_SNAPSHOTS)))


def test_record_orders_assessments_canonically():
    """Assessments are stored in execution order."""
    rec = _record(assessments=(_assessment(Op.EXPIRE_SNAPSHOTS), _assessment(Op.REWRITE_DATA_FILES)))
    assert [a.operation for a in rec.assessments] == [Op.REWRITE_DATA_FILES, Op.EXPIRE_SNAPSHOTS]


def test_direct_construction_refuses_assessments_out_of_order():
    """Building the aggregate directly with assessments out of execution order is refused."""
    with pytest.raises(InvariantViolation, match="execution order"):
        TableReconciliation(
            id=TableReconciliationId(REC_1),
            table_uuid=TableId("t-1"),
            reconciled_at=NOW,
            wake_reasons={WakeReason.SCHEDULE: 1},
            dry_run=False,
            outcome=ReconciliationOutcome.PLANNED,
            skip_reason=None,
            assessments=(_assessment(Op.EXPIRE_SNAPSHOTS), _assessment(Op.REWRITE_DATA_FILES)),
            drifted_partitions=(),
            plan_start=PlanStart.NOTHING_TO_START,
            run_ids={},
            policy_id=DEFAULT_POLICY_ID,
            policy_name=DEFAULT_NAME,
            policy_version=1,
            policy_target=None,
        )


def test_a_reconciliation_with_a_plan_starts_pending():
    """Due assessments make a maintenance plan, in execution order, whose start is pending."""
    rec = _record(
        assessments=(_due(Op.EXPIRE_SNAPSHOTS), _assessment(Op.REWRITE_MANIFESTS), _due(Op.REWRITE_DATA_FILES))
    )
    assert rec.plan_operations() == (Op.REWRITE_DATA_FILES, Op.EXPIRE_SNAPSHOTS)
    assert rec.plan_start is PlanStart.PENDING
    assert rec.run_ids == {}


def test_a_reconciliation_with_nothing_due_has_nothing_to_start():
    """Without a due assessment the plan is empty and there is nothing to start."""
    rec = _record(
        assessments=(
            _assessment(Op.REWRITE_DATA_FILES, AssessmentReason.WAITING_FOR_WRITES),
            _assessment(Op.EXPIRE_SNAPSHOTS, AssessmentReason.IN_RUN_COOLDOWN),
        )
    )
    assert rec.plan_operations() == ()
    assert rec.plan_start is PlanStart.NOTHING_TO_START


def test_a_dry_run_plans_nothing_even_with_due_assessments():
    """A dry run keeps its due assessments but plans no run."""
    rec = _record(dry_run=True, assessments=(_due(Op.REWRITE_DATA_FILES),))
    assert rec.assessments[0].is_due is True
    assert rec.plan_operations() == ()
    assert rec.plan_start is PlanStart.NOTHING_TO_START


def test_a_manual_run_under_a_dry_run_plans_its_requested_operations():
    """A manual run still runs what it asked for under a dry-run policy, and the record keeps the dry run flag."""
    rec = _record(
        dry_run=True,
        wake_reasons={WakeReason.MANUAL_RUN: 1},
        assessments=(
            _assessment(Op.REWRITE_DATA_FILES, AssessmentReason.MANUALLY_REQUESTED),
            _assessment(Op.EXPIRE_SNAPSHOTS, AssessmentReason.NOT_REQUESTED),
        ),
    )
    assert rec.dry_run is True
    assert rec.plan_operations() == (Op.REWRITE_DATA_FILES,)
    assert rec.plan_start is PlanStart.PENDING


def test_a_skip_has_nothing_to_start():
    """A skipped reconciliation assessed nothing and has nothing to start."""
    rec = _record(outcome=ReconciliationOutcome.SKIPPED, skip_reason="paused", assessments=())
    assert rec.skip_reason == "paused"
    assert rec.plan_operations() == ()
    assert rec.plan_start is PlanStart.NOTHING_TO_START


def test_a_skip_cannot_be_pending():
    """Building a skipped reconciliation with a pending start is refused."""
    with pytest.raises(InvariantViolation, match="nothing to start"):
        TableReconciliation(
            id=TableReconciliationId(REC_1),
            table_uuid=TableId("t-1"),
            reconciled_at=NOW,
            wake_reasons={WakeReason.SCHEDULE: 1},
            dry_run=False,
            outcome=ReconciliationOutcome.SKIPPED,
            skip_reason="paused",
            assessments=(),
            drifted_partitions=(),
            plan_start=PlanStart.PENDING,
            run_ids={},
            policy_id=DEFAULT_POLICY_ID,
            policy_name=DEFAULT_NAME,
            policy_version=1,
            policy_target=None,
        )


def test_record_start_moves_pending_to_started_with_the_run_ids():
    """Recording the start keeps the run of each planned operation."""
    rec = _pending()

    changed = rec.record_start({Op.REWRITE_DATA_FILES: RUN_1, Op.EXPIRE_SNAPSHOTS: RUN_2})

    assert changed is True
    assert rec.plan_start is PlanStart.STARTED
    assert rec.run_ids == {Op.REWRITE_DATA_FILES: RUN_1, Op.EXPIRE_SNAPSHOTS: RUN_2}


def test_record_start_again_with_the_same_run_ids_changes_nothing():
    """A retried start with the same runs is accepted and changes nothing."""
    rec = _pending()
    rec.record_start({Op.REWRITE_DATA_FILES: RUN_1, Op.EXPIRE_SNAPSHOTS: RUN_2})

    changed = rec.record_start({Op.EXPIRE_SNAPSHOTS: RUN_2, Op.REWRITE_DATA_FILES: RUN_1})

    assert changed is False
    assert rec.plan_start is PlanStart.STARTED
    assert rec.run_ids == {Op.REWRITE_DATA_FILES: RUN_1, Op.EXPIRE_SNAPSHOTS: RUN_2}


def test_record_start_with_other_run_ids_after_the_start_is_refused():
    """A start already recorded with other runs cannot be recorded again."""
    rec = _pending()
    rec.record_start({Op.REWRITE_DATA_FILES: RUN_1, Op.EXPIRE_SNAPSHOTS: RUN_2})

    with pytest.raises(PlanStartAlreadyRecorded):
        rec.record_start({Op.REWRITE_DATA_FILES: RUN_2, Op.EXPIRE_SNAPSHOTS: RUN_1})
    assert rec.run_ids == {Op.REWRITE_DATA_FILES: RUN_1, Op.EXPIRE_SNAPSHOTS: RUN_2}


def test_record_start_with_run_ids_for_another_operation_is_refused():
    """The runs started are those of the plan's operations, no more and no fewer."""
    rec = _pending()

    with pytest.raises(InvariantViolation, match="maintenance plan"):
        rec.record_start({Op.REWRITE_DATA_FILES: RUN_1, Op.REWRITE_MANIFESTS: RUN_2})
    with pytest.raises(InvariantViolation, match="maintenance plan"):
        rec.record_start({Op.REWRITE_DATA_FILES: RUN_1})
    assert (rec.plan_start, rec.run_ids) == (PlanStart.PENDING, {})


def test_record_start_refuses_one_run_for_two_operations():
    """Each run belongs to one operation."""
    rec = _pending()

    with pytest.raises(InvariantViolation, match="each run belongs to one operation"):
        rec.record_start({Op.REWRITE_DATA_FILES: RUN_1, Op.EXPIRE_SNAPSHOTS: RUN_1})


def test_record_start_with_no_runs_is_refused():
    """A started plan names its runs."""
    rec = _pending()

    with pytest.raises(InvariantViolation):
        rec.record_start({})


def test_record_start_on_nothing_to_start_raises_plan_start_already_recorded():
    """A reconciliation with nothing to start cannot record a start."""
    rec = _record()

    with pytest.raises(PlanStartAlreadyRecorded):
        rec.record_start({Op.EXPIRE_SNAPSHOTS: RUN_1})


def test_record_start_after_start_failed_raises_plan_start_already_recorded():
    """A plan whose start failed cannot be recorded started."""
    rec = _pending()
    rec.record_start_failed()

    with pytest.raises(PlanStartAlreadyRecorded):
        rec.record_start({Op.REWRITE_DATA_FILES: RUN_1, Op.EXPIRE_SNAPSHOTS: RUN_2})
    assert (rec.plan_start, rec.run_ids) == (PlanStart.START_FAILED, {})


def test_record_start_failed_moves_pending_to_start_failed_once():
    """A failed start is recorded once; recording it again changes nothing."""
    rec = _pending()

    assert rec.record_start_failed() is True
    assert rec.plan_start is PlanStart.START_FAILED
    assert rec.record_start_failed() is False
    assert rec.plan_start is PlanStart.START_FAILED


def test_record_start_failed_after_the_start_raises_plan_start_already_recorded():
    """A started plan cannot be recorded as failed to start."""
    rec = _pending()
    rec.record_start({Op.REWRITE_DATA_FILES: RUN_1, Op.EXPIRE_SNAPSHOTS: RUN_2})

    with pytest.raises(PlanStartAlreadyRecorded):
        rec.record_start_failed()


def test_record_not_started_moves_pending_to_not_started():
    """A plan never started is recorded not started; recording it again changes nothing."""
    rec = _pending()

    assert rec.record_not_started() is True
    assert rec.plan_start is PlanStart.NOT_STARTED
    assert rec.run_ids == {}
    assert rec.record_not_started() is False


def test_record_not_started_on_nothing_to_start_raises_plan_start_already_recorded():
    """A reconciliation with nothing to start has no start to give up."""
    rec = _record()

    with pytest.raises(PlanStartAlreadyRecorded):
        rec.record_not_started()


def test_drifted_partitions_are_kept_as_given():
    """The drifted partitions are kept in the order and with the values given."""
    partitions = (
        DriftedPartition(spec_id=1, values=("2026-11-10", 3, None), since=NOW - timedelta(hours=2)),
        DriftedPartition(spec_id=0, values=(True, 1.5), since=NOW - timedelta(days=1)),
    )

    rec = _record(drifted_partitions=partitions)

    assert rec.drifted_partitions == partitions


def test_an_assessment_is_due_by_its_reason():
    """An assessment is due exactly when its reason is a due reason."""
    assert _due(Op.REWRITE_DATA_FILES).is_due is True
    assert _assessment(Op.REWRITE_DATA_FILES, AssessmentReason.IN_FAILURE_BACKOFF).is_due is False


def test_an_assessment_keeps_its_evidence():
    """An assessment carries the evidence behind its reason."""
    assessment = MaintenanceRunAssessment(
        operation=Op.EXPIRE_SNAPSHOTS,
        reason=AssessmentReason.IN_FAILURE_BACKOFF,
        measurements=(),
        next_eligible_at=NOW + timedelta(hours=1),
        last_run_at=NOW - timedelta(hours=1),
        consecutive_failures=2,
        intervention_reason=None,
        last_written_at=None,
    )
    assert (assessment.last_run_at, assessment.consecutive_failures) == (NOW - timedelta(hours=1), 2)


def test_an_assessment_refuses_negative_failures():
    """Failed runs in a row are never negative."""
    with pytest.raises(InvariantViolation):
        MaintenanceRunAssessment(
            operation=Op.EXPIRE_SNAPSHOTS, reason=AssessmentReason.IN_FAILURE_BACKOFF, consecutive_failures=-1
        )


def test_an_assessment_is_immutable():
    """An assessment cannot be changed after creation."""
    assessment = _assessment(Op.EXPIRE_SNAPSHOTS)
    with pytest.raises(AttributeError, match="is immutable"):
        assessment.reason = AssessmentReason.NOT_IN_POLICY


def test_assigning_wrong_type_is_rejected():
    """A field assigned the wrong type raises InvariantViolation."""
    rec = _record()
    with pytest.raises(InvariantViolation):
        rec.reconciled_at = "yesterday"


def test_assignment_rechecks_invariants():
    """Assigning runs to a reconciliation with nothing to start is rejected and changes nothing."""
    rec = _record()
    with pytest.raises(InvariantViolation):
        rec.run_ids = {Op.EXPIRE_SNAPSHOTS: RUN_1}
    assert rec.run_ids == {}


def test_record_keeps_policy_id_version_and_target():
    """A record points at the policy by id, with its name then, its version and where it was attached."""
    target = PolicyTarget(type=PolicyTargetType.NAMESPACE, path=("prod", "sales"))
    name = TableMaintenancePolicyName(value="nightly")
    rec = _record(policy_id=NIGHTLY, policy_name=name, policy_version=4, policy_target=target)
    assert (rec.policy_id, rec.policy_name, rec.policy_version, rec.policy_target) == (NIGHTLY, name, 4, target)


def test_record_rejects_a_policy_version_below_one():
    """A policy version is at least 1."""
    with pytest.raises(InvariantViolation):
        _record(policy_version=0)
