"""Define the reconcile_service_on_fakes helper."""

from __future__ import annotations

from typing import TYPE_CHECKING

from context.table_maintenance.application.service.table_reconciliation import ReconcileTableService
from tests.context.table_maintenance.fakes.in_memory_table_metrics_store import InMemoryTableMetricsStore
from tests.context.table_maintenance.fakes.in_memory_table_reconciliations_repo import (
    InMemoryTableReconciliationsRepo,
)

if TYPE_CHECKING:
    from context.table_maintenance.application.domain.model.table import PartitionSelectionSettings
    from context.table_maintenance.application.port.inbound.table_maintenance_policy import (
        ResolveApplicableTableMaintenancePolicyUseCase,
    )
    from context.table_maintenance.application.port.inbound.table_reconciliation import ReconcileTableUseCase
    from context.table_maintenance.application.port.outbound.table import (
        ReadTableMetadataGateway,
        TableMetricsStore,
        TablesRepo,
    )
    from context.table_maintenance.application.port.outbound.table_reconciliation import TableReconciliationsRepo


def reconcile_service_on_fakes(
    tables_repo: TablesRepo,
    catalog: ReadTableMetadataGateway,
    resolve_applicable_policy: ResolveApplicableTableMaintenancePolicyUseCase,
    metrics_store: TableMetricsStore | None = None,
    *,
    reconciliations_repo: TableReconciliationsRepo | None = None,
    partition_selection: PartitionSelectionSettings | None = None,
) -> ReconcileTableUseCase:
    """Return the reconcile service on the given fakes, with empty in-memory stores for those not given.

    The partition selection is passed only when one is given, so the service keeps its own default otherwise.
    """
    store = InMemoryTableMetricsStore() if metrics_store is None else metrics_store
    reconciliations = InMemoryTableReconciliationsRepo() if reconciliations_repo is None else reconciliations_repo
    if partition_selection is None:
        return ReconcileTableService(
            tables_repo, catalog, resolve_applicable_policy, reconciliations, metrics_store=store
        )
    return ReconcileTableService(
        tables_repo,
        catalog,
        resolve_applicable_policy,
        reconciliations,
        metrics_store=store,
        partition_selection=partition_selection,
    )
