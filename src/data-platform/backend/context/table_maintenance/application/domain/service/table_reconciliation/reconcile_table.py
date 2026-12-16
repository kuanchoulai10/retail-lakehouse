"""Define the reconcile_table domain service."""

from __future__ import annotations

from typing import TYPE_CHECKING

from context.table_maintenance.application.domain.model.shared import (
    MaintenanceAssessment,
    MaintenancePlan,
)
from context.table_maintenance.application.domain.model.table_reconciliation import (
    MaintenanceRunAssessment,
    ReconciledTable,
    ReconciliationOutcome,
    TableReconciliation,
)
from context.table_maintenance.application.domain.service.table import (
    assess_maintenance,
    assess_manual_maintenance,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime

    from context.table_maintenance.application.domain.model.shared import (
        DriftedPartition,
        MaintenanceOperation,
        OperationAssessment,
        PolicyTarget,
        TableId,
        TableMaintenancePolicyId,
        TableObservation,
        TableReconciliationId,
    )
    from context.table_maintenance.application.domain.model.table import (
        MaintenanceState,
        OperationCooldowns,
        PartitionSelectionSettings,
    )
    from context.table_maintenance.application.domain.model.table_maintenance_policy import (
        MaintenancePolicyContent,
        TableMaintenancePolicyName,
    )
    from context.table_maintenance.application.domain.model.table_reconciliation import WakeReason

_NOT_FOUND = "not_found"


def reconcile_table(
    *,
    reconciliation_id: TableReconciliationId,
    table_uuid: TableId,
    state: MaintenanceState,
    policy: MaintenancePolicyContent,
    policy_id: TableMaintenancePolicyId,
    policy_name: TableMaintenancePolicyName,
    policy_version: int,
    policy_target: PolicyTarget | None,
    observation: TableObservation | None,
    wake_reasons: Mapping[WakeReason, int],
    manual: Sequence[MaintenanceOperation] | None,
    previous_drifted: tuple[DriftedPartition, ...],
    now: datetime,
    cooldowns: OperationCooldowns,
    partition_selection: PartitionSelectionSettings,
) -> ReconciledTable:
    """Reconcile a table once: assess each operation against the applied policy and decide the maintenance plan.

    A table the state skips (dropped, unmanaged or undecided), or one the catalog does not show under
    its uuid (no ``observation``, or one of another table), is skipped: no assessment, an empty plan,
    and the drifted partitions of the previous reconciliation carried over. A manual run (``manual``)
    plans the requested operations on the whole table, under a dry run too, measures nothing and
    carries the drifted partitions over. Otherwise each operation is assessed (``assess_maintenance``)
    and the plan is the due operations, empty under a dry run; the drifted partitions are those the
    assessment tracked. The reconciliation is recorded at ``now`` with the wake reasons and the policy,
    its plan start ``pending`` when the plan holds an operation.
    """
    skip_reason = state.skip_reason()
    if skip_reason is None and (observation is None or observation.table_uuid != table_uuid.value):
        skip_reason = _NOT_FOUND
    if skip_reason is not None or observation is None:
        assessment, plan = MaintenanceAssessment(drifted_partitions=previous_drifted), MaintenancePlan()
    elif manual is not None:
        assessment = assess_manual_maintenance(manual).with_changes(drifted_partitions=previous_drifted)
        plan = assessment.plan()
    else:
        assessment = assess_maintenance(
            state,
            policy,
            observation,
            now,
            previous_drifted=previous_drifted,
            cooldowns=cooldowns,
            partition_selection=partition_selection,
        )
        plan = MaintenancePlan() if policy.dry_run else assessment.plan()
    reconciliation = TableReconciliation.record(
        id=reconciliation_id,
        table_uuid=table_uuid,
        reconciled_at=now,
        wake_reasons=wake_reasons,
        dry_run=policy.dry_run,
        outcome=ReconciliationOutcome.PLANNED if skip_reason is None else ReconciliationOutcome.SKIPPED,
        skip_reason=skip_reason,
        assessments=[_run_assessment(a) for a in assessment.operations],
        drifted_partitions=assessment.drifted_partitions,
        policy_id=policy_id,
        policy_name=policy_name,
        policy_version=policy_version,
        policy_target=policy_target,
    )
    return ReconciledTable(reconciliation=reconciliation, plan=plan)


def _run_assessment(assessment: OperationAssessment) -> MaintenanceRunAssessment:
    """Return the maintenance run assessment the reconciliation keeps of one operation: its reason and evidence."""
    return MaintenanceRunAssessment(
        operation=assessment.operation,
        reason=assessment.reason,
        measurements=assessment.measurements,
        next_eligible_at=assessment.next_eligible_at,
        last_run_at=assessment.last_run_at,
        last_written_at=assessment.last_written_at,
        consecutive_failures=assessment.consecutive_failures,
        intervention_reason=assessment.intervention_reason,
    )
