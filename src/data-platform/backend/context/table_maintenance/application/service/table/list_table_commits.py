"""Define the ListTableCommitsService."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, NoReturn

from context.table_maintenance.application.domain.model.shared import TableId
from context.table_maintenance.application.exceptions import NotFoundError
from context.table_maintenance.application.port.inbound.table import (
    ListTableCommitsUseCase,
    ListTableCommitsUseCaseInput,
    ListTableCommitsUseCaseOutput,
)
from context.table_maintenance.application.port.outbound.table import (
    TableCommitSelection,
    TableMetadataRef,
)
from context.table_maintenance.application.service.table.summary_int import summary_int

if TYPE_CHECKING:
    from typing import Any

    from context.table_maintenance.application.domain.model.table import Table
    from context.table_maintenance.application.port.outbound.table import (
        ReadTableMetadataGateway,
        TablesRepo,
    )


def _load_catalog_table(tables_repo: TablesRepo, uuid: str) -> tuple[Table, TableMetadataRef]:
    table = tables_repo.get(TableId(uuid))
    if table is None:
        raise NotFoundError(f"table {uuid} not found")
    name = table.name
    return table, TableMetadataRef(name.catalog, name.namespace, name.table)


def _raise_not_in_catalog(table: Table) -> NoReturn:
    name = table.name
    raise NotFoundError(f"table {name.catalog}.{name.namespace}.{name.table} is not in the catalog")


def _to_item(commit: dict[str, Any]) -> ListTableCommitsUseCaseOutput.Commit:
    summary = commit["summary"]
    return ListTableCommitsUseCaseOutput.Commit(
        snapshot_id=commit["snapshot_id"],
        parent_id=commit["parent_id"],
        committed_at=datetime.fromisoformat(commit["committed_at"]),
        operation=commit["operation"],
        writer=commit["writer"],
        schema_id=commit["schema_id"],
        added_records=summary_int(summary, "added-records"),
        deleted_records=summary_int(summary, "deleted-records"),
        added_data_files=summary_int(summary, "added-data-files"),
        deleted_data_files=summary_int(summary, "deleted-data-files"),
        added_delete_files=summary_int(summary, "added-delete-files"),
        removed_delete_files=summary_int(summary, "removed-delete-files"),
        summary=summary,
    )


class ListTableCommitsService(ListTableCommitsUseCase):
    """List the commits of a table from the catalog, newest first."""

    def __init__(self, tables_repo: TablesRepo, catalog_gateway: ReadTableMetadataGateway) -> None:
        """Bind the repo and the catalog gateway."""
        self._tables_repo = tables_repo
        self._catalog_gateway = catalog_gateway

    def execute(self, request: ListTableCommitsUseCaseInput) -> ListTableCommitsUseCaseOutput:
        """Return the commits or raise NotFoundError."""
        table, ref = _load_catalog_table(self._tables_repo, request.uuid)
        page = self._catalog_gateway.list_commits(
            ref,
            TableCommitSelection(
                limit=request.limit,
                since=request.since,
                before=request.before,
                writer=request.writer,
            ),
        )
        if page is None or page.table_uuid != table.id.value:
            _raise_not_in_catalog(table)
        return ListTableCommitsUseCaseOutput(
            items=tuple(_to_item(commit) for commit in page.commits),
            truncated=page.truncated,
        )
