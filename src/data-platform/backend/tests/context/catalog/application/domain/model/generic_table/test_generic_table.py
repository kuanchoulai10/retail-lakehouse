"""Test the GenericTableId identifier and the GenericTable aggregate."""

from __future__ import annotations

import pytest

from base import InvariantViolation
from context.catalog.application.domain.model.generic_table import GenericTable, GenericTableId


def test_generic_table_id_joins_catalog_namespace_and_name_with_the_unit_separator():
    """The value is the catalog, the namespace parts and the name, joined by U+001F."""
    table_id = GenericTableId.of("sales", ("a", "b.c"), "events")

    assert table_id.value == "sales\x1fa\x1fb.c\x1fevents"
    assert (table_id.catalog, table_id.namespace, table_id.name) == ("sales", ("a", "b.c"), "events")


def test_generic_table_keeps_what_it_was_defined_with():
    """A generic table is its format, base location, doc and properties; it has no schema or uuid."""
    table = GenericTable(
        id=GenericTableId.of("sales", ("retail",), "events"),
        format="delta",
        base_location="s3://w/events",
        doc="clicks",
        properties={"owner": "data-eng"},
    )

    assert (table.format, table.base_location, table.doc, table.properties) == (
        "delta",
        "s3://w/events",
        "clicks",
        {"owner": "data-eng"},
    )


@pytest.mark.parametrize(
    ("catalog", "namespace", "name", "message"),
    [
        ("a\x1fb", ("c",), "t", "catalog name must not contain"),
        ("sales", ("a\x1fb",), "t", "namespace parts must not contain"),
        ("sales", ("a",), "t\x1fu", "generic table name must not contain"),
    ],
)
def test_generic_table_id_refuses_the_unit_separator_inside_any_component(catalog, namespace, name, message):
    """A U+001F inside the catalog, a namespace part or the name would split differently, so it is refused."""
    with pytest.raises(ValueError, match=message):
        GenericTableId.of(catalog, namespace, name)


def test_generic_table_id_is_built_positionally_and_strict():
    """The id keeps its positional form and takes only a string."""
    assert GenericTableId("sales\x1fretail\x1fevents") == GenericTableId.of("sales", ("retail",), "events")
    with pytest.raises(InvariantViolation):
        GenericTableId(1)  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    ("field", "value"),
    [("format", 1), ("base_location", 2), ("doc", b"clicks"), ("properties", {"a": 1}), ("properties", [("a", "b")])],
)
def test_assigning_a_wrong_type_is_rejected_and_changes_nothing(field: str, value: object):
    """Every assignment is validated strictly; a rejected one leaves the generic table as it was."""
    table = GenericTable(
        id=GenericTableId.of("sales", ("retail",), "events"),
        format="delta",
        base_location=None,
        doc=None,
        properties={"owner": "data-eng"},
    )
    before = table.model_dump()

    with pytest.raises(InvariantViolation):
        setattr(table, field, value)

    assert table.model_dump() == before


@pytest.mark.parametrize(
    ("catalog", "namespace", "name", "message"),
    [
        (" ", ("a",), "t", "catalog name must not be blank"),
        ("sales", (), "t", "namespace must have at least one part"),
        ("sales", (" ",), "t", "namespace parts must not be blank"),
        ("sales", ("a",), "", "generic table name must not be blank"),
        ("sales", ("a",), "  ", "generic table name must not be blank"),
        ("a\x1fb", ("c",), "t", "catalog name must not contain the unit separator U+001F"),
        ("sales", ("a\x1fb",), "t", "namespace parts must not contain the unit separator U+001F"),
        ("sales", ("a",), "t\x1fu", "generic table name must not contain the unit separator U+001F"),
        ("sales", ("a\x1fb",), " ", "namespace parts must not contain the unit separator U+001F"),
    ],
)
def test_generic_table_id_from_names_refuses_a_blank_component_with_the_forms_text(catalog, namespace, name, message):
    """A blank catalog, no namespace, a blank part or a blank name is refused with the form's text.

    The namespace is checked whole before the name, as the form did.
    """
    with pytest.raises(InvariantViolation) as refused:
        GenericTableId.from_names(catalog, namespace, name)

    assert str(refused.value) == message


def test_generic_table_id_in_a_valid_multi_level_namespace_still_builds():
    """An id in a namespace of several levels, with dots and spaces inside its parts, is built as before."""
    built = GenericTableId.of("sales", ("a.b", "c d", "e"), "x y.z")

    assert (built.catalog, built.namespace, built.name) == ("sales", ("a.b", "c d", "e"), "x y.z")


@pytest.mark.parametrize(
    ("catalog", "namespace", "name"),
    [("a\x1fb", ("c",), "t"), ("sales", ("a\x1fb",), "t"), ("sales", ("a",), "t\x1fu")],
)
def test_generic_table_id_from_names_refuses_the_unit_separator_anywhere(
    catalog: str, namespace: tuple[str, ...], name: str
):
    """U+001F in the catalog, a part or the name is refused, never another object's id."""
    with pytest.raises(InvariantViolation, match="must not contain the unit separator U\\+001F"):
        GenericTableId.from_names(catalog, namespace, name)


def test_generic_table_id_of_keeps_whitespace_only_names():
    """``of`` holds only the structural rule, so an object Polaris holds under blank names still has an id."""
    built = GenericTableId.of(" ", (" ", "a"), "  ")

    assert (built.catalog, built.namespace, built.name) == (" ", (" ", "a"), "  ")


def test_generic_table_id_from_names_builds_the_same_id_as_of():
    """Names a user gives that pass the form's rules are the same id ``of`` builds."""
    assert GenericTableId.from_names("sales", ("a.b", "c d"), "x y") == GenericTableId.of(
        "sales", ("a.b", "c d"), "x y"
    )
