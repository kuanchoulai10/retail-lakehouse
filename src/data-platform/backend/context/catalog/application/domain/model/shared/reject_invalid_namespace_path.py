"""Define the reject_invalid_namespace_path function."""

from __future__ import annotations

from base import InvariantViolation
from context.catalog.application.domain.model.shared.reject_blank import reject_blank
from context.catalog.application.domain.model.shared.reject_unit_separator import reject_unit_separator


def reject_invalid_namespace_path(catalog: str, parts: tuple[str, ...]) -> None:
    """Raise InvariantViolation unless ``parts`` in ``catalog`` is a namespace an id can name.

    The catalog is not blank, the namespace has at least one part, no part is blank, and
    neither the catalog nor a part holds U+001F, checked in that order. Dots and spaces are
    ordinary characters of a part.
    """
    reject_blank("catalog name", catalog)
    if not parts:
        raise InvariantViolation("namespace must have at least one part")
    reject_blank("namespace parts", *parts)
    reject_unit_separator("catalog name", catalog)
    reject_unit_separator("namespace parts", *parts)
