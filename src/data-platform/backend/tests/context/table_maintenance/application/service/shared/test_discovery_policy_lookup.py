"""Test DiscoveryPolicyLookup.could_manage_any: live tables are read only when no place policy includes."""

from __future__ import annotations

import pytest

from context.table_maintenance.application.domain.model.catalog import Catalog
from context.table_maintenance.application.domain.model.namespace import Namespace
from context.table_maintenance.application.domain.model.shared import CatalogId, NamespaceId, TableId
from context.table_maintenance.application.domain.model.table import Table, TableName
from context.table_maintenance.application.service.shared import DiscoveryPolicyLookup
from tests.context.table_maintenance.application.domain.service.table_discovery_policy.discovery_policy_samples import (  # noqa: E501
    MANAGE_ALL,
    MANAGE_ORDERS,
    NOW,
    UNMANAGE_ALL,
)
from tests.context.table_maintenance.discovery_decision_samples import MANAGED
from tests.context.table_maintenance.fakes.in_memory_catalogs_repo import InMemoryCatalogsRepo
from tests.context.table_maintenance.fakes.in_memory_namespaces_repo import InMemoryNamespacesRepo
from tests.context.table_maintenance.fakes.in_memory_policy_placements_store import InMemoryPolicyPlacementsStore
from tests.context.table_maintenance.fakes.in_memory_table_discovery_policies_repo import (
    InMemoryTableDiscoveryPoliciesRepo,
)
from tests.context.table_maintenance.fakes.in_memory_tables_repo import InMemoryTablesRepo
from tests.context.table_maintenance.fakes.track_calls import track_calls

ORDERS = TableName(catalog="iceberg", namespace="sales", table="orders")


class _Catalog:
    """Catalog iceberg with namespace sales, recorded, and the discovery policies the tests attach."""

    def __init__(self) -> None:
        self.tables = InMemoryTablesRepo()
        self.catalogs = InMemoryCatalogsRepo()
        self.namespaces = InMemoryNamespacesRepo()
        self.placements = InMemoryPolicyPlacementsStore(self.catalogs, self.namespaces, self.tables)
        self.policies = InMemoryTableDiscoveryPoliciesRepo()
        for policy in (MANAGE_ALL, MANAGE_ORDERS, UNMANAGE_ALL):
            self.policies.create(policy)
        self.catalogs.create(Catalog.register(CatalogId("iceberg"), NOW))
        self.namespaces.create(Namespace.register(NamespaceId.of("iceberg", ("sales",)), NOW))

    def hold_on_catalog(self, policy) -> None:
        catalog = self.catalogs.get(CatalogId("iceberg"))
        assert catalog is not None
        catalog.attach_discovery_policy(policy.id, NOW)
        self.catalogs.update(catalog)

    def hold_on_namespace(self, policy) -> None:
        namespace = self.namespaces.get(NamespaceId.of("iceberg", ("sales",)))
        assert namespace is not None
        namespace.attach_discovery_policy(policy.id, NOW)
        self.namespaces.update(namespace)

    def live_table(self, *, holds=None) -> None:
        table = Table.register(TableId("u-1"), ORDERS, MANAGED, NOW)
        if holds is not None:
            table.attach_discovery_policy(holds.id, NOW)
        self.tables.create(table)

    def lookup_tracking_table_reads(self) -> tuple[DiscoveryPolicyLookup, list[tuple[str, str]]]:
        """Read the catalog for a scan, then log every read of the live tables from here on."""
        lookup = DiscoveryPolicyLookup.for_catalog(
            "iceberg", self.catalogs, self.namespaces, self.policies, self.placements, self.tables
        )
        log: list[tuple[str, str]] = []
        track_calls(
            self.tables, "list_by_statuses", "tables.list_by_statuses", log, lambda statuses: str(len(statuses))
        )
        return lookup, log


@pytest.mark.parametrize("place", ["catalog", "namespace"])
def test_a_place_policy_that_includes_skips_the_live_table_read(place: str):
    """A catalog or namespace policy that includes answers True, and the catalog's tables are never read."""
    world = _Catalog()
    if place == "catalog":
        world.hold_on_catalog(MANAGE_ALL)
    else:
        world.hold_on_namespace(MANAGE_ALL)
    world.live_table(holds=UNMANAGE_ALL)
    lookup, log = world.lookup_tracking_table_reads()

    assert lookup.could_manage_any() is True
    assert log == []


def test_exclude_only_places_fall_back_to_a_table_policy_that_includes():
    """When the catalog's policy only excludes, a live table holding a policy that includes answers True."""
    world = _Catalog()
    world.hold_on_catalog(UNMANAGE_ALL)
    world.live_table(holds=MANAGE_ORDERS)
    lookup, log = world.lookup_tracking_table_reads()

    assert lookup.could_manage_any() is True
    assert log == [("tables.list_by_statuses", "3")]
