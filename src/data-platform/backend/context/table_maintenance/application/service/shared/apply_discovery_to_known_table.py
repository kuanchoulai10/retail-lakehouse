"""Define the apply_discovery_to_known_table function."""

from __future__ import annotations

from typing import TYPE_CHECKING

from context.table_maintenance.application.domain.service.table import apply_discovery
from context.table_maintenance.application.port.outbound.table import (
    SendTableChangeGatewayInput,
)
from context.table_maintenance.application.service.shared.known_table_outcome import (
    KnownTableOutcome,
)

if TYPE_CHECKING:
    from datetime import datetime

    from context.table_maintenance.application.domain.model.table import (
        Table,
        TableChange,
        TableName,
    )
    from context.table_maintenance.application.domain.model.table_discovery_policy import (
        ManagementDecision,
    )
    from context.table_maintenance.application.port.outbound.table import (
        SendTableChangeGateway,
        TablesRepo,
    )


def apply_discovery_to_known_table(  # noqa: PLR0913
    table: Table,
    name: TableName,
    decision: ManagementDecision,
    tables_repo: TablesRepo,
    table_change_gateway: SendTableChangeGateway,
    seen_change: TableChange | None,
    now: datetime,
    *,
    last_committed_at: datetime | None = None,
) -> KnownTableOutcome:
    """Apply one discovery of a known, live table, save what changed and tell the runtime.

    ``apply_discovery`` renames, decides and moves the last commit of the table; ``decision`` is what
    the caller made with the table's current name and its uuid. A rename, a management change or a
    change of only what decided it is stored in one full update (with what decided it and the last
    commit); a table whose only change is a newer commit gets just that written, so this copy of the
    table, read before any other writer's change, never puts the rest of it back. The runtime is sent
    what ``DiscoveryApplied.notification`` says: ``stopped`` for a table the decision unmanages,
    ``managed`` for one it manages again (as a managed table, so its workflow starts again under the
    same ID and checks it at once), and ``seen_change`` for a managed table whose management did not
    change (a ``DECISION_CHANGED`` included), when ``seen_change`` is given.
    """
    applied = apply_discovery(table, name, decision, now, last_committed_at=last_committed_at)
    if applied.needs_full_save:
        tables_repo.update(table)
    elif applied.commit_moved and last_committed_at is not None:
        tables_repo.record_last_commit(table.id, last_committed_at)
    notification = applied.notification(seen_change, managed=table.is_managed)
    if notification is not None:
        _send(table_change_gateway, table, notification)
    notified = notification is not None and applied.change.notification() is None
    return KnownTableOutcome(renamed=applied.renamed, change=applied.change, notified=notified)


def _send(gateway: SendTableChangeGateway, table: Table, change: TableChange) -> None:
    gateway.send(
        SendTableChangeGatewayInput(
            table_uuid=table.id.value,
            table_name=table.name.fully_qualified(),
            change=change.value,
            is_managed=table.is_managed,
        )
    )
