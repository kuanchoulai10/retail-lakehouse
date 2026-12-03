"""Test the CatalogId identifier."""

from __future__ import annotations

import pytest

from base import InvariantViolation
from context.catalog.application.domain.model.catalog import CatalogId


def test_catalog_id_is_the_catalog_name():
    """The value and the name are the catalog name."""
    catalog_id = CatalogId.of("sales")

    assert (catalog_id.value, catalog_id.name) == ("sales", "sales")


def test_catalog_name_with_the_unit_separator_is_refused():
    """U+001F joins a catalog to its namespace parts in child ids, so a name cannot hold it."""
    with pytest.raises(ValueError, match="catalog name must not contain the unit separator U\\+001F"):
        CatalogId.of("a\x1fb")


@pytest.mark.parametrize("name", ["", "  ", "\x1f"])
def test_catalog_id_from_names_refuses_a_blank_name(name: str):
    """A blank catalog name names no catalog, so it is refused with the catalog form's text."""
    with pytest.raises(InvariantViolation, match="^catalog name must not be blank$"):
        CatalogId.from_names(name)


def test_catalog_id_refuses_the_unit_separator_as_an_invariant():
    """The unit separator refusal is a domain invariant, answered like any other refused value."""
    with pytest.raises(InvariantViolation, match="^catalog name must not contain the unit separator U\\+001F$"):
        CatalogId.of("a\x1fb")


def test_catalog_id_keeps_dots_and_spaces():
    """Dots and spaces are ordinary characters of a catalog name."""
    assert CatalogId.of("sales eu.west").name == "sales eu.west"


def test_catalog_id_of_keeps_a_whitespace_only_name():
    """``of`` holds only the structural rule, so a catalog Polaris holds under a blank name still has an id."""
    assert CatalogId.of(" ").name == " "


def test_catalog_id_from_names_builds_the_same_id_as_of():
    """A name a user gives that passes the form's rules is the same id ``of`` builds."""
    assert CatalogId.from_names("sales") == CatalogId.of("sales")
