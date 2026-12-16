"""Define a scripted fake of the reconcile_table activity."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from temporalio import activity
from temporalio.exceptions import ApplicationError

from context.table_maintenance.adapter.hybrid.temporal.contracts.table_reconciliation import (
    TableReconciliationActivity,
)

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Callable


class ScriptedReconcileActivity:
    """Record every reconcile request, answer it with ``script(request)`` and save the reconciliation it decided.

    A plan the script answers ``recorded`` is saved under the request's reconciliation id, as the
    reconcile service saves it (a retry with the same id replaces it): with the request's time and
    wake reasons, the plan's outcome and policy, and its plan start, ``pending`` when the plan has
    operations and ``nothing_to_start`` otherwise. ``failures`` counts the next requests that fail
    non-retryably, saving nothing; ``gate``, when set, holds every request (after it is recorded)
    until the test opens it.
    """

    def __init__(self, script: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        """Hold the script that answers reconcile requests, with no reconciliation saved."""
        self.script = script
        self.failures = 0
        self.gate: asyncio.Event | None = None
        self.requests: list[dict[str, Any]] = []
        self.saved: dict[str, dict[str, Any]] = {}

    @activity.defn(name=TableReconciliationActivity.RECONCILE_TABLE)
    async def reconcile_table(self, request: dict[str, Any]) -> dict[str, Any]:
        """Answer a reconcile request with the script after the optional gate, or fail while failures remain."""
        self.requests.append(request)
        if self.gate is not None:
            await self.gate.wait()
        if self.failures > 0:
            self.failures -= 1
            raise ApplicationError("reconcile failed", non_retryable=True)
        plan = self.script(request)
        if plan["recorded"]:
            self.saved[request["reconciliation_id"]] = {
                "reconciliation_id": request["reconciliation_id"],
                "table_uuid": request["table_uuid"],
                "reconciled_at": request["now"],
                "wake_reasons": request["wake_reasons"],
                "dry_run": plan["dry_run"],
                "status": plan["status"],
                "skip_reason": plan["reason"],
                "plan_start": "pending" if plan["operations"] else "nothing_to_start",
                "run_ids": {},
                "policy_id": plan["policy_id"],
                "policy_name": plan["policy_name"],
                "policy_version": plan["policy_version"],
                "policy_target": plan["policy_target"],
            }
        return plan
