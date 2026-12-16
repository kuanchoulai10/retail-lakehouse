"""Define the saved_reconciliation helper."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from context.table_maintenance.application.domain.model.shared import (
    AssessmentReason,
    MaintenanceOperation,
    Measurement,
    MeasurementComparison,
    MeasurementUnit,
    PolicyTarget,
    TableId,
    TableMaintenancePolicyId,
    TableMaintenanceRunId,
    TableReconciliationId,
)
from context.table_maintenance.application.domain.model.table_maintenance_policy import TableMaintenancePolicyName
from context.table_maintenance.application.domain.model.table_reconciliation import (
    MaintenanceRunAssessment,
    ReconciliationOutcome,
    TableReconciliation,
    WakeReason,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from context.table_maintenance.application.domain.model.shared import DriftedPartition
    from context.table_maintenance.application.port.outbound.table_reconciliation import TableReconciliationsRepo

_DUE_COMPACTION = MaintenanceRunAssessment(
    operation=MaintenanceOperation.REWRITE_DATA_FILES,
    reason=AssessmentReason.DRIFTED,
    measurements=(
        Measurement(
            key="small_files",
            observed=12,
            unit=MeasurementUnit.COUNT,
            threshold=10,
            comparison=MeasurementComparison.AT_LEAST,
        ),
        Measurement(key="data_bytes", observed=5, unit=MeasurementUnit.BYTES),
    ),
)


def saved_reconciliation(  # noqa: PLR0913
    repo: TableReconciliationsRepo,
    *,
    reconciliation_id: str = "rc-00000000000000000000000001",
    table_uuid: str = "table-1",
    reconciled_at: datetime = datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
    wake_reasons: dict[str, int] | None = None,
    dry_run: bool = False,
    skip_reason: str | None = None,
    assessments: Sequence[MaintenanceRunAssessment] = (_DUE_COMPACTION,),
    run_ids: dict[str, str] | None = None,
    start_failed: bool = False,
    policy_id: str = "mp-00000000000000000000000000",
    policy_name: str = "default",
    policy_version: int = 3,
    policy_target: PolicyTarget | None = None,
    drifted_partitions: Sequence[DriftedPartition] = (),
) -> TableReconciliation:
    """Save a reconciliation as a reconcile and its recorded start leave it, and return it.

    By default it planned a due compaction and started it as ``mr-…01``. ``run_ids`` records a
    start with those runs (``{}`` leaves the start pending, or nothing to start for an empty plan),
    ``start_failed`` a failed start, and ``skip_reason`` a skip with no assessment.
    """
    reconciliation = TableReconciliation.record(
        id=TableReconciliationId(reconciliation_id),
        table_uuid=TableId(table_uuid),
        reconciled_at=reconciled_at,
        wake_reasons={WakeReason(r): n for r, n in (wake_reasons or {"schedule": 1}).items()},
        dry_run=dry_run,
        outcome=ReconciliationOutcome.PLANNED if skip_reason is None else ReconciliationOutcome.SKIPPED,
        skip_reason=skip_reason,
        assessments=() if skip_reason is not None else assessments,
        drifted_partitions=tuple(drifted_partitions),
        policy_id=TableMaintenancePolicyId(policy_id),
        policy_name=TableMaintenancePolicyName(value=policy_name),
        policy_version=policy_version,
        policy_target=policy_target,
    )
    runs = {"rewrite_data_files": "mr-00000000000000000000000001"} if run_ids is None else run_ids
    if start_failed:
        reconciliation.record_start_failed()
    elif runs:
        reconciliation.record_start({MaintenanceOperation(op): TableMaintenanceRunId(run) for op, run in runs.items()})
    repo.save(reconciliation)
    return reconciliation
