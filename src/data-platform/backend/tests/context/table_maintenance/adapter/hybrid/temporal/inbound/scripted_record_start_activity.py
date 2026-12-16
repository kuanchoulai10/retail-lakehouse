"""Define a recording fake of the record_reconciliation_start activity."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from temporalio import activity
from temporalio.exceptions import ApplicationError

from context.table_maintenance.adapter.hybrid.temporal.contracts.table_reconciliation import (
    TableReconciliationActivity,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


class ScriptedRecordStartActivity:
    """Keep every plan start the workflow records and write it onto the reconciliation saved under its id.

    ``saved`` is the reconcile fake's store of reconciliations. ``failures`` counts the next requests
    that fail non-retryably; a failed request is not kept in ``starts`` and leaves the reconciliation
    pending. ``hook``, when set, is awaited with each request before it is answered.
    """

    def __init__(self, saved: dict[str, dict[str, Any]]) -> None:
        """Start with no starts, no failures and no hook, writing onto ``saved``."""
        self.failures = 0
        self.saved = saved
        self.starts: list[dict[str, Any]] = []
        self.hook: Callable[[dict[str, Any]], Awaitable[None]] | None = None

    @activity.defn(name=TableReconciliationActivity.RECORD_RECONCILIATION_START)
    async def record_reconciliation_start(self, request: dict[str, Any]) -> dict[str, Any]:
        """Keep the request and record the start on its reconciliation, or fail while failures remain."""
        if self.hook is not None:
            await self.hook(request)
        if self.failures > 0:
            self.failures -= 1
            raise ApplicationError("record start failed", non_retryable=True)
        self.starts.append(request)
        reconciliation = self.saved[request["reconciliation_id"]]
        reconciliation["plan_start"] = request["start"]
        reconciliation["run_ids"] = request["run_ids"]
        return {"recorded": True}
