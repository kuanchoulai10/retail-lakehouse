"""Test the NamespaceId identifier and the Namespace aggregate."""

from __future__ import annotations

import pytest

from base import InvariantViolation
from context.catalog.application.domain.model.namespace import Namespace, NamespaceId


def test_namespace_id_joins_catalog_and_parts_with_the_unit_separator():
    """The value is the catalog then the parts, each joined by U+001F."""
    namespace_id = NamespaceId.of("sales", ("a", "b"))

    assert namespace_id.value == "sales\x1fa\x1fb"
    assert namespace_id.catalog == "sales"
    assert namespace_id.parts == ("a", "b")


def test_namespace_part_with_dot_stays_one_part():
    """A dot is not a separator: ``a.b`` is one part and comes back unchanged."""
    namespace_id = NamespaceId.of("sales", ("a.b",))

    assert namespace_id.parts == ("a.b",)
    assert namespace_id == NamespaceId.of("sales", ("a.b",))
    assert namespace_id != NamespaceId.of("sales", ("a", "b"))


def test_namespace_exposes_catalog_and_parts_of_its_id():
    """The aggregate reads its catalog and parts from its id and keeps its properties."""
    namespace = Namespace(id=NamespaceId.of("sales", ("a", "b c")), properties={"owner": "de"})

    assert (namespace.catalog, namespace.parts, namespace.properties) == ("sales", ("a", "b c"), {"owner": "de"})


def test_namespace_equality_is_by_identity_not_properties():
    """Two copies of the same namespace id are equal whatever their properties."""
    first = Namespace(id=NamespaceId.of("sales", ("raw",)), properties={})
    second = Namespace(id=NamespaceId.of("sales", ("raw",)), properties={"k": "v"})

    assert first == second
    assert first != Namespace(id=NamespaceId.of("sales", ("other",)), properties={})


@pytest.mark.parametrize(
    ("catalog", "parts", "message"),
    [
        ("a\x1fb", ("c",), "catalog name must not contain"),
        ("sales", ("a\x1fb",), "namespace parts must not contain"),
    ],
)
def test_namespace_id_refuses_the_unit_separator_inside_a_catalog_or_part(catalog, parts, message):
    """A U+001F inside the catalog or a part would split into a different namespace, so it is refused."""
    with pytest.raises(ValueError, match=message):
        NamespaceId.of(catalog, parts)


def test_namespace_id_is_built_positionally_and_strict():
    """The id keeps its positional form and takes only a string."""
    assert NamespaceId("sales\x1fraw") == NamespaceId.of("sales", ("raw",))
    with pytest.raises(InvariantViolation):
        NamespaceId(1)  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize("value", [{"a": 1}, [("a", "b")], None])
def test_assigning_wrong_properties_is_rejected_and_changes_nothing(value: object):
    """Properties are a map of text to text; a rejected assignment leaves the namespace as it was."""
    namespace = Namespace(id=NamespaceId.of("sales", ("raw",)), properties={"owner": "de"})

    with pytest.raises(InvariantViolation):
        namespace.properties = value  # ty: ignore[invalid-assignment]

    assert namespace.properties == {"owner": "de"}


@pytest.mark.parametrize(
    ("catalog", "parts", "message"),
    [
        (" ", ("a",), "catalog name must not be blank"),
        ("\x1f", ("a",), "catalog name must not be blank"),
        ("sales", (), "namespace must have at least one part"),
        ("a\x1fb", (), "namespace must have at least one part"),
        ("sales", ("",), "namespace parts must not be blank"),
        ("sales", ("a", " "), "namespace parts must not be blank"),
        ("a\x1fb", ("c",), "catalog name must not contain the unit separator U+001F"),
        ("sales", ("a\x1fb",), "namespace parts must not contain the unit separator U+001F"),
    ],
)
def test_namespace_id_from_names_refuses_a_blank_or_missing_part_with_the_forms_text(catalog, parts, message):
    """A blank catalog, no parts or a blank part is refused before the unit separator, in that order."""
    with pytest.raises(InvariantViolation) as refused:
        NamespaceId.from_names(catalog, parts)

    assert str(refused.value) == message


def test_namespace_id_of_a_valid_multi_level_namespace_still_builds():
    """A namespace of several levels, with dots and spaces inside its parts, is built as before."""
    namespace_id = NamespaceId.of("sales", ("a.b", "c d", "e"))

    assert (namespace_id.catalog, namespace_id.parts) == ("sales", ("a.b", "c d", "e"))


@pytest.mark.parametrize("parts", [(), ("",), ("a", " ")])
def test_namespace_id_from_names_rejects_empty_or_blank_parts(parts: tuple[str, ...]):
    """A namespace needs at least one part and none may be blank."""
    with pytest.raises(InvariantViolation):
        NamespaceId.from_names("sales", parts)


def test_namespace_id_from_names_rejects_a_part_with_the_unit_separator():
    """U+001F joins the parts in a path, so it cannot be inside one."""
    with pytest.raises(InvariantViolation, match="U\\+001F"):
        NamespaceId.from_names("sales", ("a\x1fb",))


def test_namespace_id_from_names_rejects_a_blank_catalog():
    """A blank catalog name is refused."""
    with pytest.raises(InvariantViolation):
        NamespaceId.from_names(" ", ("a",))


def test_namespace_id_from_names_keeps_dots_and_spaces():
    """Dots and spaces are ordinary characters of a part."""
    assert NamespaceId.from_names("sales", ("a.b", "c d")).parts == ("a.b", "c d")


def test_namespace_id_from_names_rejects_a_catalog_with_the_unit_separator():
    """A catalog holding U+001F would reroute to another catalog, so it is refused."""
    with pytest.raises(InvariantViolation, match="catalog name must not contain the unit separator"):
        NamespaceId.from_names("a\x1fb", ("c",))


def test_namespace_id_of_keeps_whitespace_only_names():
    """``of`` holds only the structural rule, so a namespace Polaris holds under blank names still has an id."""
    namespace_id = NamespaceId.of(" ", (" ", "a", "  "))

    assert (namespace_id.catalog, namespace_id.parts) == (" ", (" ", "a", "  "))


def test_namespace_id_from_names_builds_the_same_id_as_of():
    """Names a user gives that pass the form's rules are the same id ``of`` builds."""
    assert NamespaceId.from_names("sales", ("a.b", "c d")) == NamespaceId.of("sales", ("a.b", "c d"))
