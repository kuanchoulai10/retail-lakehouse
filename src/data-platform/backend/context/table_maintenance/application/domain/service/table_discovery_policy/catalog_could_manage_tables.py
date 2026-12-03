"""Define the catalog_could_manage_tables domain service."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

    from context.table_maintenance.application.domain.model.table_discovery_policy import TableDiscoveryPolicy


def catalog_could_manage_tables(
    place_policies: Iterable[TableDiscoveryPolicy],
    table_policies: Iterable[TableDiscoveryPolicy],
) -> bool:
    """Return whether some table of a catalog could end up managed by the discovery policies attached in it.

    ``place_policies`` are the policies its catalog and namespaces hold, ``table_policies`` those its
    tables hold. A table could end up managed only when one of them can include some table; with no
    policy, or exclude-only ones, every table there is not managed. ``table_policies`` is consumed only
    when no place policy can include, so a caller may read the tables lazily.
    """
    return any(policy.can_include() for policy in place_policies) or any(
        policy.can_include() for policy in table_policies
    )
