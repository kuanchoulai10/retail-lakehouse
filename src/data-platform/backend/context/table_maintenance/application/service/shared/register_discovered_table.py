"""Define the register_discovered_table function."""

from __future__ import annotations

from typing import TYPE_CHECKING

from context.table_maintenance.application.domain.model.shared import TableId
from context.table_maintenance.application.domain.model.table import Table, TableManagementChange, TableName
from context.table_maintenance.application.port.outbound.table import (
    SendTableChangeGatewayInput,
)
from context.table_maintenance.application.service.shared.registration_outcome import (
    RegistrationOutcome,
)

if TYPE_CHECKING:
    from datetime import datetime

    from context.table_maintenance.application.domain.model.table_discovery_policy import (
        ManagementDecision,
    )
    from context.table_maintenance.application.port.outbound.table import (
        SendTableChangeGateway,
        TableMetadata,
        TablesRepo,
    )


def register_discovered_table(
    found: TableMetadata,
    decision: ManagementDecision,
    tables_repo: TablesRepo,
    table_change_gateway: SendTableChangeGateway,
    now: datetime,
) -> RegistrationOutcome:
    """Register an unknown table as its discovery decision says, recording what decided it.

    A managing decision registers the table as managed and sends what a table becoming managed
    sends (``managed``), which starts its reconciliation workflow and checks the table at once. An
    unmanaging one registers it as unmanaged and sends nothing, so the registry lists
    every table discovery has seen. Either way the table starts with its newest commit.
    """
    name = TableName(catalog=found.catalog, namespace=found.namespace, table=found.table)
    table = Table.register(TableId(found.table_uuid), name, decision, now)
    table.record_last_commit(found.last_committed_at)
    tables_repo.create(table)
    if not table.is_managed:
        return RegistrationOutcome.UNMANAGED
    notification = TableManagementChange.MANAGED.notification()
    if notification is None:
        msg = "a table becoming managed must notify the runtime"
        raise AssertionError(msg)
    table_change_gateway.send(
        SendTableChangeGatewayInput(
            table_uuid=table.id.value,
            table_name=name.fully_qualified(),
            change=notification.value,
            is_managed=table.is_managed,
        )
    )
    return RegistrationOutcome.MANAGED
