"""Test catalog_could_manage_tables: whether some table of a catalog could end up managed."""

from __future__ import annotations

from typing import TYPE_CHECKING

from context.table_maintenance.application.domain.service.table_discovery_policy import (
    catalog_could_manage_tables,
)
from tests.context.table_maintenance.application.domain.service.table_discovery_policy.discovery_policy_samples import (  # noqa: E501
    MANAGE_ALL,
    MANAGE_ORDERS,
    UNMANAGE_ALL,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from context.table_maintenance.application.domain.model.table_discovery_policy import TableDiscoveryPolicy


def _never_read() -> Iterator[TableDiscoveryPolicy]:
    raise AssertionError("the tables' policies were read")
    yield  # pragma: no cover


def test_no_policy_anywhere_cannot_manage():
    """A catalog where no place and no table holds a policy has no table that could end up managed."""
    assert catalog_could_manage_tables((), ()) is False


def test_a_place_policy_that_includes_can_manage_without_reading_tables():
    """A catalog or namespace policy that includes decides it, and the tables' policies are never read."""
    assert catalog_could_manage_tables((UNMANAGE_ALL, MANAGE_ALL), _never_read()) is True


def test_exclude_only_place_policies_fall_back_to_table_policies():
    """When every place policy only excludes, a table's own policy that includes decides it."""
    assert catalog_could_manage_tables((UNMANAGE_ALL,), (UNMANAGE_ALL, MANAGE_ORDERS)) is True


def test_a_table_policy_that_includes_with_no_place_policy_can_manage():
    """With no place policy, a table's own policy that includes is enough."""
    assert catalog_could_manage_tables((), (MANAGE_ORDERS,)) is True


def test_no_policy_that_includes_cannot_manage():
    """Exclude-only policies on the places and the tables leave no table that could end up managed."""
    assert catalog_could_manage_tables((UNMANAGE_ALL,), (UNMANAGE_ALL,)) is False
