"""Define the reject_blank function."""

from __future__ import annotations

from base import InvariantViolation


def reject_blank(what: str, *values: str) -> None:
    """Raise InvariantViolation when any of ``values`` is blank: empty, or only whitespace.

    A blank catalog, namespace part or name names nothing. U+001F counts as whitespace, so a
    component that is only the separator is refused as blank. ``what`` names the component.
    """
    if any(not value.strip() for value in values):
        raise InvariantViolation(f"{what} must not be blank")
