"""Test the GetTableReconciliationService."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from base import InvariantViolation
from context.table_maintenance.application.domain.model.shared import (
    AssessmentReason,
    DriftedPartition,
    MaintenanceOperation,
)
from context.table_maintenance.application.domain.model.table_reconciliation import MaintenanceRunAssessment
from context.table_maintenance.application.exceptions import NotFoundError
from context.table_maintenance.application.port.inbound.table_reconciliation import (
    GetTableReconciliationUseCaseInput,
    ListTableReconciliationsUseCaseInput,
)
from context.table_maintenance.application.service.table_reconciliation import (
    GetTableReconciliationService,
    ListTableReconciliationsService,
)
from tests.context.table_maintenance.fakes.in_memory_table_maintenance_policies_repo import (
    InMemoryTableMaintenancePoliciesRepo,
)
from tests.context.table_maintenance.fakes.in_memory_table_reconciliations_repo import (
    InMemoryTableReconciliationsRepo,
)
from tests.context.table_maintenance.fakes.saved_reconciliation import saved_reconciliation

REC_1 = "rc-00000000000000000000000001"
UNKNOWN = "rc-00000000000000000000000009"


def test_get_reconciliation_by_id() -> None:
    """A recorded reconciliation reads by id with the fields the listing shows for it."""
    repo, policies = InMemoryTableReconciliationsRepo(), InMemoryTableMaintenancePoliciesRepo()
    saved_reconciliation(repo)

    got = GetTableReconciliationService(repo, policies).execute(
        GetTableReconciliationUseCaseInput(reconciliation_id=REC_1)
    )

    (listed,) = (
        ListTableReconciliationsService(repo, policies)
        .execute(ListTableReconciliationsUseCaseInput(table_uuid="table-1"))
        .items
    )
    assert got.model_dump() == listed.model_dump()
    assert got.assessments[0].run_id == "mr-00000000000000000000000001"
    assert got.plan_start == "started"


def test_get_reconciliation_answers_reasons_evidence_and_drifted_partitions() -> None:
    """One reconciliation read by id answers its reasons, evidence, drifted partitions and plan start."""
    repo, policies = InMemoryTableReconciliationsRepo(), InMemoryTableMaintenancePoliciesRepo()
    since = datetime(2026, 11, 9, 8, 0, tzinfo=UTC)
    saved_reconciliation(
        repo,
        assessments=(
            MaintenanceRunAssessment(
                operation=MaintenanceOperation.REWRITE_DATA_FILES,
                reason=AssessmentReason.IN_RUN_COOLDOWN,
                last_run_at=since,
                next_eligible_at=since + timedelta(hours=1),
            ),
        ),
        drifted_partitions=(DriftedPartition(spec_id=0, values=("eu",), since=since),),
        run_ids={},
    )

    got = GetTableReconciliationService(repo, policies).execute(
        GetTableReconciliationUseCaseInput(reconciliation_id=REC_1)
    )

    (assessment,) = got.assessments
    assert (assessment.reason, assessment.due, assessment.last_run_at, assessment.next_eligible_at) == (
        "in_run_cooldown",
        False,
        since,
        since + timedelta(hours=1),
    )
    assert got.plan_start == "nothing_to_start"
    assert [(p.spec_id, p.values, p.since) for p in got.drifted_partitions] == [(0, ("eu",), since)]


def test_get_unknown_reconciliation_is_not_found() -> None:
    """An id nothing was recorded under is NotFoundError."""
    service = GetTableReconciliationService(InMemoryTableReconciliationsRepo(), InMemoryTableMaintenancePoliciesRepo())

    with pytest.raises(NotFoundError):
        service.execute(GetTableReconciliationUseCaseInput(reconciliation_id=UNKNOWN))


def test_get_a_malformed_id_is_a_client_error() -> None:
    """An id that is not an rc- id is refused as invalid, not looked up."""
    service = GetTableReconciliationService(InMemoryTableReconciliationsRepo(), InMemoryTableMaintenancePoliciesRepo())

    with pytest.raises(InvariantViolation):
        service.execute(GetTableReconciliationUseCaseInput(reconciliation_id="not-an-id"))
