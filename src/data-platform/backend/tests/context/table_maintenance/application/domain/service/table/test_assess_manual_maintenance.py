"""Test the assessment of a manual run: the requested operations are due, the others are not requested."""

from __future__ import annotations

from context.table_maintenance.application.domain.model.shared import AssessmentReason, PlannedOperation
from context.table_maintenance.application.domain.model.shared import MaintenanceOperation as Op
from context.table_maintenance.application.domain.service.table import assess_manual_maintenance


def test_requested_operations_are_manually_requested_and_the_rest_not_requested():
    """Each requested operation is due on the whole table; the others are not requested and not measured."""
    assessment = assess_manual_maintenance([Op.REWRITE_MANIFESTS])
    assert [(a.operation, a.reason) for a in assessment.operations] == [
        (Op.REWRITE_DATA_FILES, AssessmentReason.NOT_REQUESTED),
        (Op.REWRITE_MANIFESTS, AssessmentReason.MANUALLY_REQUESTED),
        (Op.EXPIRE_SNAPSHOTS, AssessmentReason.NOT_REQUESTED),
        (Op.REMOVE_ORPHAN_FILES, AssessmentReason.NOT_REQUESTED),
    ]
    requested = assessment.operations[1]
    assert requested.planned == PlannedOperation(operation=Op.REWRITE_MANIFESTS)
    assert all(a.planned is None for a in assessment.operations if a is not requested)
    assert all(a.measurements == () and a.next_eligible_at is None for a in assessment.operations)
    assert assessment.drifted_partitions == ()


def test_a_repeated_request_plans_the_operation_once():
    """An operation requested twice is planned once."""
    plan = assess_manual_maintenance([Op.EXPIRE_SNAPSHOTS, Op.EXPIRE_SNAPSHOTS]).plan()
    assert plan.operations == (PlannedOperation(operation=Op.EXPIRE_SNAPSHOTS),)


def test_the_plan_follows_the_operation_order():
    """The plan runs the requested operations in the order operations run, whatever order they were asked in."""
    plan = assess_manual_maintenance([Op.REMOVE_ORPHAN_FILES, Op.EXPIRE_SNAPSHOTS, Op.REWRITE_DATA_FILES]).plan()
    assert [p.operation for p in plan.operations] == [
        Op.REWRITE_DATA_FILES,
        Op.EXPIRE_SNAPSHOTS,
        Op.REMOVE_ORPHAN_FILES,
    ]
    assert all(p.partitions == () for p in plan.operations)
