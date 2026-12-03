"""Define the ReadTableMetadataGateway outbound port."""

from __future__ import annotations

from abc import abstractmethod
from typing import TYPE_CHECKING

from base import Gateway

if TYPE_CHECKING:
    from context.table_maintenance.application.domain.model.shared import TableObservation
    from context.table_maintenance.application.port.outbound.table.read_table_metadata.list_input import (
        ReadTableMetadataGatewayListInput,
    )
    from context.table_maintenance.application.port.outbound.table.read_table_metadata.table_commit_page import (
        TableCommitPage,
    )
    from context.table_maintenance.application.port.outbound.table.read_table_metadata.table_commit_selection import (
        TableCommitSelection,
    )
    from context.table_maintenance.application.port.outbound.table.read_table_metadata.table_metadata import (
        TableMetadata,
    )
    from context.table_maintenance.application.port.outbound.table.read_table_metadata.table_metadata_ref import (
        TableMetadataRef,
    )


class ReadTableMetadataGateway(Gateway):
    """Read table identities and statistics from the Iceberg catalog.

    Every read of a catalog the server refuses the platform's credential for raises
    CatalogAccessDeniedError.
    """

    @abstractmethod
    def catalog_exists(self, catalog: str) -> bool:
        """Return whether the catalog exists, holding tables or not, as the catalog answers now.

        A catalog the platform's credential cannot read raises CatalogAccessDeniedError.
        """

    @abstractmethod
    def namespace_exists(self, catalog: str, namespace: str) -> bool:
        """Return whether the dot-joined namespace exists, holding tables or not.

        A catalog that does not exist raises CatalogNotFoundError.
        """

    @abstractmethod
    def list_tables(
        self,
        input: ReadTableMetadataGatewayListInput,  # noqa: A002
    ) -> list[TableMetadataRef]:
        """List the tables of a catalog, or of one namespace and every namespace under it."""

    @abstractmethod
    def load_table(self, ref: TableMetadataRef) -> TableMetadata | None:
        """Return the table with its uuid and its newest commit time (aware UTC), or None when it does not exist."""

    @abstractmethod
    def observe_table(self, ref: TableMetadataRef) -> TableObservation | None:
        """Return the table's statistics as the domain observation, or None when it does not exist.

        Every time in it is aware UTC, and a count the catalog leaves unset reads 0.
        """

    @abstractmethod
    def list_commits(
        self,
        ref: TableMetadataRef,
        selection: TableCommitSelection,
    ) -> TableCommitPage | None:
        """Return up to ``selection.limit`` of the commits ``selection`` keeps, newest first.

        None when the table does not exist.
        """
