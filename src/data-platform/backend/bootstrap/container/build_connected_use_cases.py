"""Provide the build_connected_use_cases function."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, cast

from bootstrap.container.build_catalog_factory import build_catalog_factory
from bootstrap.container.build_engine import build_engine
from bootstrap.container.build_gateways import build_gateways
from bootstrap.container.build_k8s_api import build_k8s_api
from bootstrap.container.build_k8s_core_api import build_k8s_core_api
from bootstrap.container.build_operation_cooldowns import build_operation_cooldowns
from bootstrap.container.build_partition_selection_settings import build_partition_selection_settings
from bootstrap.container.build_platform_settings import build_platform_settings
from bootstrap.container.build_repositories import build_repositories
from bootstrap.container.build_size_memory import build_size_memory
from bootstrap.container.build_use_cases import build_use_cases
from bootstrap.container.connect_temporal import connect_temporal
from bootstrap.container.lazy_client import LazyClient

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from kubernetes.client import CoreV1Api, CustomObjectsApi
    from temporalio.client import Client

    from bootstrap.configs import ServiceSettings, TemporalSettings
    from bootstrap.container.use_cases import UseCases
    from context.table_maintenance.adapter.hybrid.temporal.outbound.shared import (
        AsyncLoopBridge,
    )


def build_connected_use_cases(
    settings: ServiceSettings,
    bridge: AsyncLoopBridge,
    *,
    connect: Callable[[TemporalSettings], Awaitable[Client]] = connect_temporal,
    k8s_api_factory: Callable[[], CustomObjectsApi] = build_k8s_api,
    k8s_core_api_factory: Callable[[], CoreV1Api] = build_k8s_core_api,
) -> UseCases:
    """Build every use case on the configured database, Temporal and Kubernetes.

    The gateways' Temporal client is connected on ``bridge``'s loop, since the
    gateways run every call there. The Kubernetes clients are built on first use, so
    components that never submit Spark jobs start without a kubeconfig.
    """
    client = bridge.run(lambda: connect(settings.temporal))
    gateways = build_gateways(
        settings,
        client=client,
        bridge=bridge,
        k8s_api=cast("CustomObjectsApi", LazyClient(k8s_api_factory)),
        k8s_core_api=cast("CoreV1Api", LazyClient(k8s_core_api_factory)),
        catalog_factory=build_catalog_factory(settings.catalog),
    )
    return build_use_cases(
        build_repositories(build_engine(settings.database)),
        gateways,
        size_memory=build_size_memory(settings.spark),
        cooldowns=build_operation_cooldowns(settings.maintenance),
        partition_selection=build_partition_selection_settings(settings.maintenance),
        reconciliation_retention=timedelta(seconds=settings.maintenance.reconciliation_retention_seconds),
        platform_settings=build_platform_settings(settings),
    )
