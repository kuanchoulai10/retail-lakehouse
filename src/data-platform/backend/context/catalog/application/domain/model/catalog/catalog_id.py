"""Define the CatalogId identifier."""

from __future__ import annotations

from base import EntityId
from context.catalog.application.domain.model.shared import reject_blank, reject_unit_separator


class CatalogId(EntityId):
    """Identify a catalog by its name, which is unique within the catalog service."""

    @classmethod
    def of(cls, name: str) -> CatalogId:
        """Return the id of the catalog called ``name``, as the catalog service holds it.

        Raise InvariantViolation when the name holds U+001F, which joins a catalog to its namespace
        parts in a child's id; such a name would reroute child operations to another catalog.
        """
        reject_unit_separator("catalog name", name)
        return cls(name)

    @classmethod
    def from_names(cls, name: str) -> CatalogId:
        """Return the id of the catalog a user names; InvariantViolation when the name is blank, then as ``of``."""
        reject_blank("catalog name", name)
        return cls.of(name)

    @property
    def name(self) -> str:
        """Return the catalog name."""
        return self.value
