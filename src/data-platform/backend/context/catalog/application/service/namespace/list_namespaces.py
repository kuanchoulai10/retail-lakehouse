"""Define the ListNamespacesService."""

from __future__ import annotations

from typing import TYPE_CHECKING

from context.catalog.application.port.inbound.namespace import (
    ListNamespacesUseCase,
    ListNamespacesUseCaseInput,
    ListNamespacesUseCaseOutput,
)
from context.catalog.application.port.outbound.namespace import CatalogId, NamespaceId

if TYPE_CHECKING:
    from context.catalog.application.port.outbound.namespace import NamespacesRepo


class ListNamespacesService(ListNamespacesUseCase):
    """List the direct children of a namespace, or the top level of a catalog."""

    def __init__(self, namespaces_repo: NamespacesRepo) -> None:
        """Bind the repo."""
        self._namespaces_repo = namespaces_repo

    def execute(self, request: ListNamespacesUseCaseInput) -> ListNamespacesUseCaseOutput:
        """Return the direct children of the parent; the parent follows the namespace part rules."""
        if request.parent:
            parent = NamespaceId.from_names(request.catalog, request.parent)
            catalog_id, parts = CatalogId.of(parent.catalog), parent.parts
        else:
            catalog_id, parts = CatalogId.from_names(request.catalog), ()
        found = self._namespaces_repo.list_in(catalog_id, parts)
        return ListNamespacesUseCaseOutput(
            items=tuple(
                ListNamespacesUseCaseOutput.Namespace(catalog=namespace.catalog, namespace=tuple(namespace.parts))
                for namespace in found
            )
        )
