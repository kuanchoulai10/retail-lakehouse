"""Define the ViewId identifier."""

from __future__ import annotations

from base import EntityId
from context.catalog.application.domain.model.shared import (
    reject_blank,
    reject_invalid_namespace_path,
    reject_unit_separator,
)

_SEPARATOR = "\x1f"


class ViewId(EntityId):
    """Identify a view by its catalog, its namespace parts and its name, joined by U+001F.

    A namespace part may hold dots or spaces: ``a.b`` is one part.
    """

    @classmethod
    def of(cls, catalog: str, namespace: tuple[str, ...], name: str) -> ViewId:
        """Return the id of the view ``name`` in ``namespace`` of ``catalog``, as the catalog service holds it.

        Raise InvariantViolation on a U+001F inside the catalog, a namespace part or the name.
        """
        reject_unit_separator("catalog name", catalog)
        reject_unit_separator("namespace parts", *namespace)
        reject_unit_separator("view name", name)
        return cls(_SEPARATOR.join((catalog, *namespace, name)))

    @classmethod
    def from_names(cls, catalog: str, namespace: tuple[str, ...], name: str) -> ViewId:
        """Return the id of the view a user names.

        Raise InvariantViolation when the namespace breaks ``reject_invalid_namespace_path``, then
        when the name is blank, then as ``of``.
        """
        reject_invalid_namespace_path(catalog, namespace)
        reject_blank("view name", name)
        return cls.of(catalog, namespace, name)

    @property
    def catalog(self) -> str:
        """Return the name of the catalog holding the view."""
        return self.value.split(_SEPARATOR)[0]

    @property
    def namespace(self) -> tuple[str, ...]:
        """Return the parts of the namespace holding the view, outermost first."""
        return tuple(self.value.split(_SEPARATOR)[1:-1])

    @property
    def name(self) -> str:
        """Return the view's name inside its namespace."""
        return self.value.split(_SEPARATOR)[-1]
