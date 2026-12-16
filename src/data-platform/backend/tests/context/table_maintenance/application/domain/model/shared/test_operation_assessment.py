"""Test the OperationAssessment value object."""

from __future__ import annotations

import pytest

from base import InvariantViolation
from context.table_maintenance.application.domain.model.shared import (
    AssessmentReason,
    MaintenanceOperation,
    OperationAssessment,
    PlannedOperation,
)

OP = MaintenanceOperation.REWRITE_MANIFESTS
DUE = [reason for reason in AssessmentReason if reason.is_due]
NOT_DUE = [reason for reason in AssessmentReason if not reason.is_due]


@pytest.mark.parametrize("reason", DUE)
def test_a_due_assessment_plans_its_operation(reason: AssessmentReason):
    """A due assessment holds the operation it plans."""
    assessment = OperationAssessment(operation=OP, reason=reason, planned=PlannedOperation(operation=OP))
    assert (assessment.is_due, assessment.planned) == (True, PlannedOperation(operation=OP))


@pytest.mark.parametrize("reason", NOT_DUE)
def test_an_assessment_not_due_plans_nothing(reason: AssessmentReason):
    """An assessment that is not due plans no operation."""
    assessment = OperationAssessment(operation=OP, reason=reason)
    assert (assessment.is_due, assessment.planned) == (False, None)


@pytest.mark.parametrize("reason", DUE)
def test_a_due_assessment_without_a_planned_operation_is_refused(reason: AssessmentReason):
    """A due reason without a planned operation is refused."""
    with pytest.raises(InvariantViolation, match="planned"):
        OperationAssessment(operation=OP, reason=reason)


@pytest.mark.parametrize("reason", NOT_DUE)
def test_an_assessment_not_due_with_a_planned_operation_is_refused(reason: AssessmentReason):
    """A reason that is not due with a planned operation is refused."""
    with pytest.raises(InvariantViolation, match="planned"):
        OperationAssessment(operation=OP, reason=reason, planned=PlannedOperation(operation=OP))
