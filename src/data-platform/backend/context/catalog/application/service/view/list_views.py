"""Define the ListViewsService."""

from __future__ import annotations

from typing import TYPE_CHECKING

from context.catalog.application.port.inbound.view import (
    ListViewsUseCase,
    ListViewsUseCaseInput,
    ListViewsUseCaseOutput,
)
from context.catalog.application.port.outbound.view import NamespaceId

if TYPE_CHECKING:
    from context.catalog.application.port.outbound.view import ViewsRepo


class ListViewsService(ListViewsUseCase):
    """List the Iceberg views directly in a namespace."""

    def __init__(self, views_repo: ViewsRepo) -> None:
        """Bind the repo."""
        self._views_repo = views_repo

    def execute(self, request: ListViewsUseCaseInput) -> ListViewsUseCaseOutput:
        """Validate the namespace and return its views' identities."""
        found = self._views_repo.list_in(NamespaceId.from_names(request.catalog, request.namespace))
        return ListViewsUseCaseOutput(
            items=tuple(
                ListViewsUseCaseOutput.View(catalog=v.catalog, namespace=tuple(v.namespace), name=v.name) for v in found
            )
        )
