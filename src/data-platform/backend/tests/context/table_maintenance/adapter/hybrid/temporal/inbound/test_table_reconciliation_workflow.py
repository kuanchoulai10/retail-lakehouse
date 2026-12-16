"""Test the TableReconciliationWorkflow on a time-skipping Temporal test server."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from temporalio import activity
from temporalio.client import WorkflowExecutionStatus, WorkflowFailureError
from temporalio.common import SearchAttributeKey
from temporalio.converter import DataConverter
from temporalio.exceptions import ApplicationError, WorkflowAlreadyStartedError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, UnsandboxedWorkflowRunner, Worker
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner

from context.table_maintenance.adapter.hybrid.temporal.contracts.shared import (
    TASK_QUEUE,
)
from context.table_maintenance.adapter.hybrid.temporal.contracts.table_maintenance import (
    TABLE_MAINTENANCE_WORKFLOW,
    TableMaintenanceSignal,
    TableMaintenanceWorkflowInput,
    table_maintenance_workflow_id,
)
from context.table_maintenance.adapter.hybrid.temporal.contracts.table_reconciliation import (
    TABLE_RECONCILIATION_WORKFLOW,
    TableReconciliationActivity,
    TableReconciliationSignal,
    TableReconciliationWorkflowInput,
    table_reconciliation_workflow_id,
)
from context.table_maintenance.adapter.hybrid.temporal.inbound.workflows import (
    TableMaintenanceActivityPolicy,
    TableMaintenanceAttemptPolicy,
    TableReconciliationWorkflow,
)
from tests.context.table_maintenance.adapter.hybrid.temporal.inbound.eventually import (
    eventually,
)
from tests.context.table_maintenance.adapter.hybrid.temporal.inbound.register_table_search_attributes import (
    register_table_search_attributes,
)
from tests.context.table_maintenance.adapter.hybrid.temporal.inbound.scripted_id_activities import ScriptedIdActivities
from tests.context.table_maintenance.adapter.hybrid.temporal.inbound.scripted_reconcile_activity import (
    ScriptedReconcileActivity,
)
from tests.context.table_maintenance.adapter.hybrid.temporal.inbound.scripted_record_start_activity import (
    ScriptedRecordStartActivity,
)
from tests.context.table_maintenance.adapter.hybrid.temporal.inbound.scripted_runs_activities import (
    ScriptedRunsActivities,
)
from tests.context.table_maintenance.adapter.hybrid.temporal.inbound.table_maintenance_stub_workflow import (
    TableMaintenanceStubWorkflow,
)
from tests.context.table_maintenance.adapter.hybrid.temporal.inbound.table_reconciliation_activities_with_fakes import (  # noqa: E501
    table_reconciliation_activities_with_fakes,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from temporalio.client import Client, WorkflowHandle
    from temporalio.common import TypedSearchAttributes
    from temporalio.worker import WorkflowRunner

GHOST_RUN_ID = "mr-00000000000000000000000009"
OTHER_RUN_ID = "mr-00000000000000000000000008"
GONE_CHILD_ID = "table-maintenance:table-uuid=gone"
UNSIGNALLED_CHILD_ID = "table-maintenance:table-uuid=unsignalled"
# The time-skipping test server never resolves a cancel of a missing workflow, so a run given up
# under one is forgotten once the 15 minute grace without a report has passed and a lookup finds it gone.
CANCEL_GRACE = timedelta(minutes=15)

UUID = "u1"
TABLE = "iceberg.e2e.t"
WORKFLOW_ID = table_reconciliation_workflow_id(UUID)
CHILD_ID = table_maintenance_workflow_id(UUID)
COMPACTION = "rewrite_data_files"
EXPIRE = "expire_snapshots"
ORPHANS = "remove_orphan_files"
REAL_TIMEOUT_SECONDS = 20
TABLE_UUID_KEY = SearchAttributeKey.for_keyword("TableUuid")
TABLE_NAME_KEY = SearchAttributeKey.for_keyword("TableName")
OPERATIONS_KEY = SearchAttributeKey.for_keyword_list("MaintenanceOperations")
TRIGGER_KEY = SearchAttributeKey.for_keyword("MaintenanceTrigger")
CLOSING_BOUND = TableMaintenanceActivityPolicy().worst_case()


NIGHTLY_POLICY_ID = "mp-00000000000000000000000004"
POLICY = {
    "policy_id": NIGHTLY_POLICY_ID,
    "policy_name": "nightly",
    "policy_version": 4,
    "policy_target": {"type": "catalog", "path": ["prod"]},
}
NO_POLICY = {"policy_id": None, "policy_name": None, "policy_version": None, "policy_target": None}
# The settings the plan activity adds to every plan, as the worker is configured by default.
RUN_SETTINGS = {"attempt_deadline_seconds": 21600, "max_attempts": 3, "queue_wait_limit_seconds": 86400}


def _planned(*operations: str, interval: int = 3600, debounce: int | None = 300) -> dict[str, Any]:
    return {
        "status": "planned",
        "reason": None,
        "schedule_interval_seconds": interval,
        "catalog_commit_debounce_seconds": debounce,
        "table_name": TABLE,
        "operations": [{"operation": op, "content": {"operation": op}, "start_size": "S"} for op in operations],
        "dry_run": False,
        "table_found": True,
        "recorded": True,
        "priority": "P3",
        **POLICY,
        **RUN_SETTINGS,
    }


def _dry_run() -> dict[str, Any]:
    return {**_planned(), "dry_run": True}


def _skip(reason: str, interval: int = 3600, *, table_found: bool = True, debounce: int | None = 300) -> dict[str, Any]:
    return {
        "status": "skip",
        "reason": reason,
        "schedule_interval_seconds": interval,
        "catalog_commit_debounce_seconds": debounce,
        "table_name": TABLE if table_found else None,
        "operations": [],
        "dry_run": False,
        "table_found": table_found,
        "recorded": table_found,
        "priority": "P3",
        **(POLICY if table_found else NO_POLICY),
        **RUN_SETTINGS,
    }


def _starts(h: Harness) -> list[tuple[str, dict[str, str]]]:
    """Return the plan start and the run ids of each reconciliation recorded complete, in order."""
    return [(r["plan_start"], r["run_ids"]) for r in h.recorded()]


def _within_a_second(gap: timedelta, seconds: int) -> bool:
    """Tell whether ``gap`` is ``seconds`` long, allowing for the activity's run time."""
    return timedelta(seconds=seconds) <= gap < timedelta(seconds=seconds + 1)


@dataclass
class Harness:
    """Run the reconciliation workflow against a scripted plan activity and stub children."""

    env: WorkflowEnvironment
    client: Client
    plans: ScriptedReconcileActivity
    recorder: ScriptedRecordStartActivity
    runs: ScriptedRunsActivities
    unsignalled: dict[str, bool]
    ids: ScriptedIdActivities
    handle: WorkflowHandle | None = None
    sent: int = 0

    async def start(
        self, start_signal: str | None = TableReconciliationSignal.TABLE_MANAGED, **fields: Any
    ) -> WorkflowHandle:
        """Start the workflow with a start signal and the given input fields."""
        options: dict[str, Any] = {}
        if start_signal is not None:
            options = {"start_signal": start_signal, "start_signal_args": [{}]}
            self.sent += 1
        self.handle = await self.client.start_workflow(
            TABLE_RECONCILIATION_WORKFLOW,
            TableReconciliationWorkflowInput(table_uuid=UUID, **fields),
            id=WORKFLOW_ID,
            task_queue=TASK_QUEUE,
            **options,
        )
        return self.handle

    async def start_carrying(self, workflow_id: str = GONE_CHILD_ID, **fields: Any) -> WorkflowHandle:
        """Start the workflow carrying one run in flight under ``workflow_id``, started now, as continue-as-new does."""
        started_at = await self.env.get_current_time()
        return await self.start(
            start_signal=None,
            in_flight_run_ids=[GHOST_RUN_ID],
            in_flight_workflow_id=workflow_id,
            in_flight_started_at=started_at.isoformat(),
            in_flight_operation_count=1,
            **fields,
        )

    async def start_with_a_gone_child(self, **fields: Any) -> WorkflowHandle:
        """Start the workflow carrying a run in flight whose child workflow does not exist, so no signal reaches it."""
        return await self.start_carrying(GONE_CHILD_ID, **fields)

    async def start_with_an_unsignalled_run(self, **fields: Any) -> WorkflowHandle:
        """Start the workflow carrying a run in flight that no signal reaches but that still runs until it reports.

        Its workflow id names no workflow, so a raise cannot reach it, and the lookup answers it running
        until ``report_gone_child`` reports it, so the failed raise does not end it.
        """
        return await self.start_carrying(UNSIGNALLED_CHILD_ID, **fields)

    async def run_input(self) -> dict[str, Any]:
        """Return the input the reconciliation's current execution started with."""
        history = await self.client.get_workflow_handle(WORKFLOW_ID).fetch_history()
        started = history.events[0].workflow_execution_started_event_attributes
        return DataConverter.default.payload_converter.from_payloads(started.input.payloads)[0]

    async def report_gone_child(self, *, unapplied_raise: bool = False) -> None:
        """Report the carried run in flight finished, as its child would have."""
        self.unsignalled["running"] = False
        await self.signal(
            TableReconciliationSignal.MAINTENANCE_FINISHED,
            {"run_ids": [GHOST_RUN_ID], "record_failures": 0, "unapplied_raise": unapplied_raise, "raises_received": 0},
        )

    async def signal(self, name: str, payload: dict | None = None) -> None:
        """Send a signal with an optional payload to the workflow."""
        handle = self.client.get_workflow_handle(WORKFLOW_ID)
        self.sent += 1
        if payload is None:
            await handle.signal(name)
        else:
            await handle.signal(name, payload)

    async def state(self) -> dict[str, Any]:
        """Query the state of the workflow."""
        return await self.client.get_workflow_handle(WORKFLOW_ID).query("state")

    async def plan_count(self, count: int) -> list[dict[str, Any]]:
        """Wait until at least the given number of plans were requested and return the requests."""

        async def probe() -> list[dict[str, Any]]:
            return list(self.plans.requests)

        return await eventually(probe, lambda r: len(r) >= count)

    def recorded(self) -> list[dict[str, Any]]:
        """Return the saved reconciliations whose plan start is no longer pending, in the order they were saved.

        A reconciliation that planned nothing is complete when the reconcile saves it; one with
        operations once the workflow records what became of its start.
        """
        return [dict(r) for r in self.plans.saved.values() if r["plan_start"] != "pending"]

    async def records(self, count: int) -> list[dict[str, Any]]:
        """Wait until at least the given number of reconciliations were recorded complete and return them."""

        async def probe() -> list[dict[str, Any]]:
            return self.recorded()

        return await eventually(probe, lambda r: len(r) >= count)

    async def in_flight(self) -> list[str]:
        """Return the run ids of the in-flight maintenance workflow, one per planned operation."""
        state = await eventually(self.state, lambda s: s["in_flight_run_ids"])
        return state["in_flight_run_ids"]

    async def idle_after(self, before: dict[str, Any]) -> dict[str, Any]:
        """Wait until the carried in-flight run of ``before`` is no longer tracked."""
        return await eventually(
            self.state,
            lambda s: s["in_flight_run_ids"] != before["in_flight_run_ids"] and not s["planning"],
        )

    async def child_handle(self, run_ids: list[str]) -> WorkflowHandle:
        """Return the handle of the child execution that runs ``run_ids``.

        Every run of the table runs under the table's one workflow id, so the
        execution of a run is found in the reconciliation's history (all its
        runs, across continue-as-new) and the handle pins its Temporal run id.
        """

        async def started() -> dict[tuple[str, ...], str]:
            return await self.started_children()

        children = await eventually(started, lambda found: tuple(run_ids) in found)
        return self.client.get_workflow_handle(CHILD_ID, run_id=children[tuple(run_ids)])

    async def started_children(self) -> dict[tuple[str, ...], str]:
        """Map the run ids of each child the reconciliation started to that child's Temporal run id."""
        converter = DataConverter.default.payload_converter
        found: dict[tuple[str, ...], str] = {}
        temporal_run: str | None = (await self.client.get_workflow_handle(WORKFLOW_ID).describe()).run_id
        while temporal_run:
            history = await self.client.get_workflow_handle(WORKFLOW_ID, run_id=temporal_run).fetch_history()
            temporal_run = None
            initiated: dict[int, tuple[str, ...]] = {}
            for event in history.events:
                if event.HasField("workflow_execution_started_event_attributes"):
                    temporal_run = event.workflow_execution_started_event_attributes.continued_execution_run_id
                elif event.HasField("start_child_workflow_execution_initiated_event_attributes"):
                    payloads = event.start_child_workflow_execution_initiated_event_attributes.input.payloads
                    initiated[event.event_id] = tuple(converter.from_payloads(payloads)[0]["run_ids"])
                elif event.HasField("child_workflow_execution_started_event_attributes"):
                    child = event.child_workflow_execution_started_event_attributes
                    found[initiated[child.initiated_event_id]] = child.workflow_execution.run_id
        return found

    async def scheduled_activities(self) -> list[str]:
        """Return the names of the activities the reconciliation's current execution scheduled, in order."""
        history = await self.client.get_workflow_handle(WORKFLOW_ID).fetch_history()
        return [
            e.activity_task_scheduled_event_attributes.activity_type.name
            for e in history.events
            if e.HasField("activity_task_scheduled_event_attributes")
        ]

    async def child(self, run_ids: list[str]) -> dict[str, Any]:
        """Query the stub child of a run for the input it started with."""
        return await (await self.child_handle(run_ids)).query("started_with")

    async def child_summary(self, run_ids: list[str]) -> str | None:
        """Return the static summary of the child workflow of a run."""
        return await (await (await self.child_handle(run_ids)).describe()).static_summary()

    async def child_search_attributes(self, run_ids: list[str]) -> TypedSearchAttributes:
        """Return the search attributes the child workflow of a run started with."""
        return (await (await self.child_handle(run_ids)).describe()).typed_search_attributes

    async def search_attributes(self) -> TypedSearchAttributes:
        """Return the search attributes of the reconciliation workflow."""
        return (await self.client.get_workflow_handle(WORKFLOW_ID).describe()).typed_search_attributes

    async def child_status(self, run_ids: list[str]) -> WorkflowExecutionStatus | None:
        """Return the execution status of the child workflow of a run."""
        return (await (await self.child_handle(run_ids)).describe()).status

    async def complete_child(self, run_ids: list[str]) -> None:
        """Signal the stub child of a run to finish."""
        await (await self.child_handle(run_ids)).signal("complete")
        self.sent += 1

    async def ended(self) -> None:
        """Wait until the workflow has ended."""
        handle = self.client.get_workflow_handle(WORKFLOW_ID)
        await asyncio.wait_for(handle.result(), timeout=REAL_TIMEOUT_SECONDS)

    async def status(self) -> WorkflowExecutionStatus | None:
        """Return the execution status of the workflow."""
        handle = self.client.get_workflow_handle(WORKFLOW_ID)
        return (await handle.describe()).status

    async def settle(self) -> dict[str, Any]:
        """Wait until every signal sent was handled and the loop is idle again.

        Signal handlers and the loop iteration they wake run in one workflow
        activation, so a query seeing all signals handled, no wake pending and no
        plan running proves the loop has reacted to everything that was sent.
        """
        return await eventually(
            self.state,
            lambda s: s["signals_handled"] >= self.sent and not s["woken"] and not s["planning"],
        )


def _run(
    scenario: Callable[[Harness], Awaitable[None]],
    script: Callable[[dict[str, Any]], dict[str, Any]] = lambda _: _planned(),
    runner: WorkflowRunner | None = None,
    *,
    max_cached_workflows: int = 1000,
    lookup: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
) -> None:
    async def go() -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await register_table_search_attributes(env.client)
            plans = ScriptedReconcileActivity(script)
            recorder = ScriptedRecordStartActivity(plans.saved)
            runs = ScriptedRunsActivities()
            ids = ScriptedIdActivities()
            lookups = table_reconciliation_activities_with_fakes(client=env.client)
            unsignalled = {"running": True}

            @activity.defn(name=TableReconciliationActivity.GET_WORKFLOW_RUNNING)
            async def look_up(request: dict[str, Any]) -> dict[str, Any]:
                if request["workflow_id"] == UNSIGNALLED_CHILD_ID:
                    return {"running": unsignalled["running"]}
                return await lookups.get_workflow_running(request)

            async with Worker(
                env.client,
                task_queue=TASK_QUEUE,
                workflows=[TableReconciliationWorkflow, TableMaintenanceStubWorkflow],
                activities=[
                    plans.reconcile_table,
                    recorder.record_reconciliation_start,
                    lookup or look_up,
                    *runs.all(),
                    *ids.all(),
                ],
                workflow_runner=runner or SandboxedWorkflowRunner(),
                max_cached_workflows=max_cached_workflows,
            ):
                await scenario(Harness(env, env.client, plans, recorder, runs, unsignalled, ids))

    asyncio.run(go())


def test_timer_triggers_plan_every_interval():
    """Without a start signal the workflow plans only when its timer fires, then waits one planned interval."""

    async def scenario(h: Harness) -> None:
        await h.start(start_signal=None)
        started = await eventually(h.state, lambda s: s["next_plan_at"] is not None)
        await h.env.sleep(timedelta(seconds=3500))
        assert (await h.settle())["next_plan_at"] == started["next_plan_at"]
        assert h.plans.requests == []
        await h.env.sleep(timedelta(seconds=200))
        first = (await h.plan_count(1))[0]
        assert first["table_uuid"] == UUID
        assert first["manual_operations"] is None
        after_first = await h.settle()
        due = datetime.fromisoformat(after_first["next_plan_at"])
        assert _within_a_second(due - datetime.fromisoformat(first["now"]), 1800)
        await h.env.sleep(timedelta(seconds=1500))
        assert (await h.settle())["next_plan_at"] == after_first["next_plan_at"]
        assert len(h.plans.requests) == 1
        await h.env.sleep(timedelta(seconds=400))
        second = (await h.plan_count(2))[1]
        gap = datetime.fromisoformat(second["now"]) - datetime.fromisoformat(first["now"])
        assert timedelta(seconds=1800) <= gap < timedelta(seconds=1900)

    _run(scenario, script=lambda _: _planned(interval=1800))


def test_signal_with_start_plans_and_starts_child_with_abandon_semantics():
    """A start signal plans and starts a scheduled child run that outlives the parent."""

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        child = await h.child(run_ids)
        assert child["table_uuid"] == UUID
        assert child["parent_workflow_id"] == WORKFLOW_ID
        assert child["trigger"] == "scheduled"
        assert child["plan"] == _planned(COMPACTION)
        assert len(h.plans.requests) == 1
        assert (await h.state())["in_flight_workflow_id"] == CHILD_ID

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_child_runs_under_the_table_workflow_id():
    """The child runs under the table's maintenance workflow id, named by the table uuid."""

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        assert (await h.state())["in_flight_workflow_id"] == f"table-maintenance:table-uuid={UUID}"
        assert (await (await h.child_handle(run_ids)).describe()).id == f"table-maintenance:table-uuid={UUID}"

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_second_run_for_the_table_is_refused_while_one_runs():
    """A run already running under the table's workflow id refuses the next start, recorded as a failed start."""

    async def scenario(h: Harness) -> None:
        await h.client.start_workflow(
            TABLE_MAINTENANCE_WORKFLOW,
            TableMaintenanceWorkflowInput(
                run_ids=[OTHER_RUN_ID],
                table_uuid=UUID,
                parent_workflow_id="elsewhere",
                trigger="manual",
                plan=_planned(COMPACTION),
                attempt_deadline_seconds=21600,
                max_attempts=3,
                queue_wait_limit_seconds=86400,
            ),
            id=CHILD_ID,
            task_queue=TASK_QUEUE,
        )
        await h.start()
        record = (await h.records(1))[0]
        assert (await h.settle())["in_flight_run_ids"] is None
        assert record["run_ids"] == {}
        assert record["plan_start"] == "start_failed"
        started_with = await h.client.get_workflow_handle(CHILD_ID).query("started_with")
        assert started_with["run_ids"] == [OTHER_RUN_ID]

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_next_run_reuses_the_id_after_the_first_closed():
    """Once a table's run has closed, the next run starts under the same workflow id."""

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        await h.complete_child(first)
        second = (await eventually(h.state, lambda s: s["in_flight_run_ids"] not in (None, first)))["in_flight_run_ids"]
        assert (await h.state())["in_flight_workflow_id"] == CHILD_ID
        assert await h.child_status(first) == WorkflowExecutionStatus.COMPLETED
        assert await h.child_status(second) == WorkflowExecutionStatus.RUNNING
        assert (await h.child(second))["run_ids"] == second
        records = await h.records(2)
        assert [r["plan_start"] for r in records[:2]] == ["started", "started"]

    _run(scenario, script=lambda _: {**_planned(COMPACTION), "stub_lingers_seconds": 1})


def test_child_summary_names_the_table_and_the_planned_operations():
    """The child workflow summary names the table and the planned operations."""

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        assert await h.child_summary(run_ids) == (f"{TABLE} · {COMPACTION}, {EXPIRE}")

    _run(scenario, script=lambda _: _planned(COMPACTION, EXPIRE))


@pytest.mark.parametrize(
    ("start_signal", "trigger"),
    [
        (TableReconciliationSignal.TABLE_MANAGED, "scheduled"),
        (TableReconciliationSignal.TRIGGER_NOW, "manual"),
    ],
)
def test_maintenance_run_carries_table_search_attributes(start_signal: str, trigger: str):
    """The run is tagged with its table, its planned operations and what triggered it."""

    async def scenario(h: Harness) -> None:
        await h.start(start_signal=start_signal)
        run_ids = await h.in_flight()
        attributes = await h.child_search_attributes(run_ids)
        assert attributes.get(TABLE_UUID_KEY) == UUID
        assert attributes.get(TABLE_NAME_KEY) == TABLE
        assert list(attributes.get(OPERATIONS_KEY) or []) == [COMPACTION, EXPIRE]
        assert attributes.get(TRIGGER_KEY) == trigger

    _run(scenario, script=lambda _: _planned(COMPACTION, EXPIRE))


def test_reconciliation_upserts_its_table_uuid():
    """A reconciliation started without search attributes tags itself with its table and its name."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.in_flight()
        attributes = await eventually(h.search_attributes, lambda a: a.get(TABLE_NAME_KEY) is not None)
        assert attributes.get(TABLE_UUID_KEY) == UUID
        assert attributes.get(TABLE_NAME_KEY) == TABLE

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_reconciliation_follows_a_renamed_table():
    """When a later plan names the table differently, the reconciliation's table name follows it."""
    renamed = "iceberg.e2e.renamed"

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.plan_count(1)
        await eventually(h.search_attributes, lambda a: a.get(TABLE_NAME_KEY) == TABLE)
        await h.signal(TableReconciliationSignal.RECONCILE_NOW)
        await h.plan_count(2)
        attributes = await eventually(h.search_attributes, lambda a: a.get(TABLE_NAME_KEY) == renamed)
        assert attributes.get(TABLE_UUID_KEY) == UUID

    names = iter([TABLE, renamed])
    _run(scenario, script=lambda _: {**_planned(), "table_name": next(names, renamed)})


def _settled_on_a_new_run(state: dict[str, Any]) -> bool:
    """Tell whether a run other than the carried one is in flight and its plan is done."""
    return state["in_flight_run_ids"] not in (None, [GHOST_RUN_ID]) and not state["planning"]


def test_trigger_now_while_in_flight_runs_after_finish():
    """A manual trigger during a run whose child cannot be signalled is kept and planned after the run finishes."""

    async def scenario(h: Harness) -> None:
        await h.start_with_an_unsignalled_run()
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [COMPACTION]})
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE]})
        await h.settle()
        assert h.plans.requests == []
        assert (await h.state())["pending_manual"] == [EXPIRE]
        await h.report_gone_child()
        plan = (await h.plan_count(1))[0]
        assert plan["manual_operations"] == [EXPIRE]
        run = await eventually(h.state, _settled_on_a_new_run)
        assert run["pending_manual"] is None
        child = await h.child(run["in_flight_run_ids"])
        assert child["trigger"] == "manual"

    _run(scenario, script=lambda r: _planned(*(r["manual_operations"] or [COMPACTION])))


def test_trigger_now_priority_reaches_the_manual_plan_only():
    """A kept manual trigger's priority goes to its plan; the plan after its run carries none."""

    async def scenario(h: Harness) -> None:
        await h.start_with_an_unsignalled_run()
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE], "priority": "P0"})
        await h.settle()
        assert (await h.state())["pending_manual_priority"] == "P0"
        await h.report_gone_child()
        assert (await h.plan_count(1))[0]["manual_priority"] == "P0"
        run = await eventually(h.state, _settled_on_a_new_run)
        assert run["pending_manual_priority"] is None
        await h.complete_child(run["in_flight_run_ids"])
        assert (await h.plan_count(2))[1]["manual_priority"] is None

    _run(scenario, script=lambda r: _planned(*(r["manual_operations"] or [COMPACTION])))


def test_a_later_trigger_without_priority_clears_the_pending_priority():
    """A second manual trigger replaces the first, so one that names no priority clears it."""

    async def scenario(h: Harness) -> None:
        await h.start_with_an_unsignalled_run()
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE], "priority": "P0"})
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE]})
        await h.settle()
        assert (await h.state())["pending_manual_priority"] is None
        await h.report_gone_child()
        assert (await h.plan_count(1))[0]["manual_priority"] is None

    _run(scenario, script=lambda r: _planned(*(r["manual_operations"] or [COMPACTION])))


def test_trigger_now_priority_survives_continue_as_new():
    """A pending manual priority is carried through continue as new."""

    async def scenario(h: Harness) -> None:
        handle = await h.start_with_an_unsignalled_run(continue_as_new_after=2)
        first_run = handle.result_run_id
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE], "priority": "P1"})
        await h.settle()
        for _ in range(3):
            await h.signal(TableReconciliationSignal.POLICY_CHANGED)

        async def run_id_now() -> str | None:
            return (await h.client.get_workflow_handle(WORKFLOW_ID).describe()).run_id

        await eventually(run_id_now, lambda r: r != first_run)
        assert (await h.state())["pending_manual_priority"] == "P1"
        await h.report_gone_child()
        plan = (await h.plan_count(1))[0]
        assert (plan["manual_operations"], plan["manual_priority"]) == ([EXPIRE], "P1")

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_manual_trigger_in_flight_signals_the_child():
    """A manual trigger while a run is in flight raises that run's priority instead of planning another."""

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE], "priority": "P0"})
        child = await h.child_handle(run_ids)

        async def raises() -> list[str | None]:
            return await child.query("raises")

        await eventually(raises, lambda r: r == ["P0"])
        state = await eventually(h.state, lambda s: s["pending_manual"] is None)
        assert state["pending_manual_priority"] is None
        assert "manual_run" not in state["wake_reasons"]
        await h.complete_child(run_ids)
        plan = (await h.plan_count(2))[1]
        assert (plan["manual_operations"], plan["manual_priority"]) == (None, None)
        assert (await h.records(2))[1]["wake_reasons"] == {"previous_run_finished": 1}

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_manual_trigger_without_priority_raises_to_the_table_priority():
    """A manual trigger that names no priority asks the run in flight for the table's priority."""

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE]})
        child = await h.child_handle(run_ids)

        async def raises() -> list[str | None]:
            return await child.query("raises")

        await eventually(raises, lambda r: r == [None])

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_manual_trigger_to_a_gone_child_clears_the_run_and_is_planned_at_once():
    """A carried run whose workflow is gone, found when a raise cannot reach it, ends; the manual run is planned.

    The run was carried through continue-as-new, so there is no child handle to see it close; the
    failed raise looks the workflow up instead of waiting for the give-up.
    """

    async def scenario(h: Harness) -> None:
        await h.start_with_a_gone_child()
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE], "priority": "P1"})
        plan = (await h.plan_count(1))[0]
        assert (plan["manual_operations"], plan["manual_priority"]) == ([EXPIRE], "P1")
        assert (await h.records(1))[0]["wake_reasons"] == {"manual_run": 1, "previous_run_finished": 1}
        run = await eventually(h.state, _settled_on_a_new_run)
        assert run["pending_manual"] is None
        assert (await h.child(run["in_flight_run_ids"]))["trigger"] == "manual"

    _run(scenario, script=lambda r: _planned(*(r["manual_operations"] or [COMPACTION])))


def test_manual_trigger_to_an_unsignalled_run_is_planned_after_the_report():
    """A manual trigger whose raise cannot reach the run in flight stays pending and is planned once it reports."""

    async def scenario(h: Harness) -> None:
        await h.start_with_an_unsignalled_run()
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE], "priority": "P1"})
        await h.settle()
        state = await h.state()
        assert (state["pending_manual"], state["pending_manual_priority"]) == ([EXPIRE], "P1")
        assert state["wake_reasons"] == {"manual_run": 1}
        await h.report_gone_child()
        plan = (await h.plan_count(1))[0]
        assert (plan["manual_operations"], plan["manual_priority"]) == ([EXPIRE], "P1")
        assert (await h.records(1))[0]["wake_reasons"] == {"manual_run": 1, "previous_run_finished": 1}

    _run(scenario, script=lambda r: _planned(*(r["manual_operations"] or [COMPACTION])))


def test_trigger_now_without_operations_plans_all_due_as_manual():
    """A manual trigger without operations plans every due operation as a manual run."""

    async def scenario(h: Harness) -> None:
        await h.start(start_signal=TableReconciliationSignal.TRIGGER_NOW)
        run_ids = await h.in_flight()
        assert h.plans.requests[0]["manual_operations"] is None
        assert (await h.child(run_ids))["trigger"] == "manual"
        record = (await h.records(1))[0]
        assert record["wake_reasons"] == {"manual_run": 1}
        assert record["run_ids"] == {COMPACTION: run_ids[0]}

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_child_result_received_after_continue_as_new():
    """A child result that arrives after continue as new still finishes the in-flight run."""

    async def scenario(h: Harness) -> None:
        handle = await h.start(continue_as_new_after=2)
        first_run = handle.result_run_id
        run_ids = await h.in_flight()
        for _ in range(4):
            await h.signal(TableReconciliationSignal.POLICY_CHANGED)

        async def run_id_now() -> str | None:
            return (await h.client.get_workflow_handle(WORKFLOW_ID).describe()).run_id

        await eventually(run_id_now, lambda r: r != first_run)
        state = await h.state()
        assert state["in_flight_run_ids"] == run_ids
        assert state["in_flight_workflow_id"] == CHILD_ID
        assert len(h.plans.requests) == 1
        await h.complete_child(run_ids)
        await h.plan_count(2)

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_stale_maintenance_finished_is_ignored():
    """A finished signal for a run that is not in flight is ignored."""

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        await h.signal(
            TableReconciliationSignal.MAINTENANCE_FINISHED,
            {"run_ids": [OTHER_RUN_ID], "record_failures": 0, "unapplied_raise": False, "raises_received": 0},
        )
        await h.settle()
        assert (await h.state())["in_flight_run_ids"] == run_ids
        assert len(h.plans.requests) == 1

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_dropped_signal_ends_workflow_after_in_flight_run():
    """A dropped signal stops the workflow only after the in-flight run finishes."""

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        await h.signal(TableReconciliationSignal.STOP)
        state = await h.settle()
        assert state["stopping"] is True
        assert state["in_flight_run_ids"] == run_ids
        assert await h.status() == WorkflowExecutionStatus.RUNNING
        await h.complete_child(run_ids)
        await h.ended()
        assert len(h.plans.requests) == 1

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_stop_with_nothing_in_flight_ends_immediately():
    """A stop with no run in flight ends the workflow at once."""

    async def scenario(h: Harness) -> None:
        await h.start(start_signal=None)
        await h.signal(TableReconciliationSignal.STOP)
        await h.ended()
        assert h.plans.requests == []

    _run(scenario)


def test_skip_unmanaged_ends_workflow():
    """A plan that skips an unmanaged table ends the workflow."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.ended()
        assert len(h.plans.requests) == 1
        [record] = h.recorded()
        assert record["status"] == "skip"
        assert record["skip_reason"] == "unmanaged"
        assert record["wake_reasons"] == {"table_managed": 1}

    _run(scenario, script=lambda _: _skip("unmanaged"))


def test_skip_dropped_ends_workflow():
    """A plan that skips a dropped table ends the workflow."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.ended()

    _run(scenario, script=lambda _: _skip("dropped"))


def test_unmanaged_reason_ends_workflow_after_in_flight_run():
    """A table unmanaged while a run is in flight ends the workflow only after the run reports back."""
    unmanaged = {"value": False}

    def script(_: dict[str, Any]) -> dict[str, Any]:
        return _skip("unmanaged") if unmanaged["value"] else _planned(COMPACTION)

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        unmanaged["value"] = True
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        state = await h.settle()
        assert state["in_flight_run_ids"] == run_ids
        assert len(h.plans.requests) == 1
        assert await h.status() == WorkflowExecutionStatus.RUNNING
        await h.complete_child(run_ids)
        await h.ended()
        assert len(h.plans.requests) == 2
        assert h.recorded()[-1]["skip_reason"] == "unmanaged"

    _run(scenario, script=script)


def test_manual_trigger_on_a_table_missing_from_the_catalog_is_dropped():
    """A manual trigger on a table the catalog does not have is planned once and then dropped."""
    missing = {"value": True}

    def script(_: dict[str, Any]) -> dict[str, Any]:
        return _skip("not_found") if missing["value"] else _planned(COMPACTION)

    async def scenario(h: Harness) -> None:
        await h.start(start_signal=None)
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE]})
        assert (await h.plan_count(1))[0]["manual_operations"] == [EXPIRE]
        await h.settle()
        assert (await h.state())["pending_manual"] is None
        missing["value"] = False
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        await h.env.sleep(timedelta(seconds=300))
        assert (await h.plan_count(2))[1]["manual_operations"] is None
        run_ids = await h.in_flight()
        assert (await h.child(run_ids))["trigger"] == "scheduled"

    _run(scenario, script=script)


def test_plan_failure_does_not_fail_workflow():
    """A failing plan activity leaves the workflow running and retries after an hour."""

    async def scenario(h: Harness) -> None:
        h.plans.failures = 1
        await h.start()
        failed = (await h.plan_count(1))[0]
        state = await h.settle()
        assert state["in_flight_run_ids"] is None
        due = datetime.fromisoformat(state["next_plan_at"])
        assert _within_a_second(due - datetime.fromisoformat(failed["now"]), 3600)
        assert await h.status() == WorkflowExecutionStatus.RUNNING
        assert state["wake_reasons"] == {}
        assert h.recorded() == []
        await h.signal(TableReconciliationSignal.POLICY_CHANGED)
        await h.plan_count(2)
        await h.in_flight()
        assert (await h.records(1))[0]["wake_reasons"] == {"policy_changed": 1}

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_planned_empty_starts_no_child():
    """A plan with no operations starts no child run."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.plan_count(1)
        state = await h.settle()
        assert state["in_flight_run_ids"] is None
        assert len(h.plans.requests) == 1

    _run(scenario, script=lambda _: _planned())


# Per planned operation: 3 attempts of a 24 h queue wait, a 6 h deadline and a 15 min fence,
# backoffs of 60 s + 120 s, 1 h margin.
OPERATION_BUDGET = timedelta(hours=91, minutes=48)


def test_in_flight_run_is_given_up_only_after_the_child_worst_case():
    """An in-flight run is given up only after the child worst case time has passed."""

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        started_at = (await h.state())["in_flight_started_at"]
        await h.env.sleep(2 * OPERATION_BUDGET - timedelta(minutes=1))
        state = await h.settle()
        assert state["in_flight_run_ids"] == first
        assert state["in_flight_started_at"] == started_at
        assert len(h.plans.requests) == 1
        assert await h.child_status(first) == WorkflowExecutionStatus.RUNNING
        await h.env.sleep(timedelta(minutes=2))
        await h.plan_count(2)
        await eventually(h.state, lambda s: s["in_flight_run_ids"] not in (None, first) and not s["planning"])
        # The cancelled child reports back, so the next plan wakes on its finish, not on schedule.
        assert [r["wake_reasons"] for r in h.recorded()] == [{"table_managed": 1}, {"previous_run_finished": 1}]

    _run(scenario, script=lambda _: _planned(COMPACTION, EXPIRE, interval=10**6))


def test_give_up_cancels_the_stale_child_before_starting_a_new_run():
    """Giving up a stale run cancels its child before the next run starts."""

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        await h.env.sleep(OPERATION_BUDGET + timedelta(minutes=1))
        await h.plan_count(2)
        second = (await eventually(h.state, lambda s: s["in_flight_run_ids"] not in (None, first)))["in_flight_run_ids"]
        assert await h.child_status(first) == WorkflowExecutionStatus.CANCELED
        assert await h.child_status(second) == WorkflowExecutionStatus.RUNNING

    _run(scenario, script=lambda _: _planned(COMPACTION, interval=10**6))


def test_give_up_waits_for_a_cancelled_child_that_is_still_running():
    """A given-up run whose child keeps running after its cancel blocks every new run until the child is done."""
    plan = {**_planned(COMPACTION, interval=10**6), "stub_ignores_cancel": True}

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        # Twelve lookups, ending halfway to the next: once the sleep returns, the test server's clock
        # runs in real time, so a lookup timer due a few milliseconds later would fire while the
        # child's report is handled, and the test server refuses the cancel of a timer that just fired.
        await h.env.sleep(OPERATION_BUDGET + 12 * CANCEL_GRACE + CANCEL_GRACE / 2)
        state = await h.settle()
        assert state["in_flight_run_ids"] == first
        assert len(h.plans.requests) == 1
        assert await h.child_status(first) == WorkflowExecutionStatus.RUNNING
        await h.complete_child(first)
        await h.plan_count(2)
        await eventually(h.state, lambda s: s["in_flight_run_ids"] not in (None, first) and not s["planning"])
        assert [r["wake_reasons"] for r in h.recorded()] == [{"table_managed": 1}, {"previous_run_finished": 1}]

    _run(scenario, script=lambda _: plan)


def test_give_up_forgets_a_cancelled_child_that_closed_without_reporting():
    """A cancelled child that closed without reporting is noticed within the grace, and the next run starts."""
    plan = {**_planned(COMPACTION, interval=10**6), "stub_ignores_cancel": True}

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        await h.env.sleep(OPERATION_BUDGET + timedelta(minutes=5))
        assert (await h.settle())["in_flight_run_ids"] == first
        await (await h.child_handle(first)).terminate()
        await h.env.sleep(timedelta(minutes=12))
        await h.plan_count(2)
        await eventually(h.state, lambda s: s["in_flight_run_ids"] not in (None, first) and not s["planning"])

    _run(scenario, script=lambda _: plan)


def test_managed_again_while_in_flight_keeps_workflow():
    """A table managed again while a run is in flight keeps the workflow from stopping."""

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        await h.signal(TableReconciliationSignal.STOP)
        await h.signal(TableReconciliationSignal.TABLE_MANAGED)
        assert (await h.settle())["stopping"] is False
        await h.complete_child(first)
        await h.plan_count(2)
        await eventually(h.state, lambda s: s["in_flight_run_ids"] not in (None, first))
        assert await h.status() == WorkflowExecutionStatus.RUNNING

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_unmanaged_plan_with_wake_during_activity_replans():
    """An unmanaged plan followed by a wake signal during the activity plans again."""
    answers = [_skip("unmanaged"), _planned(COMPACTION)]

    async def scenario(h: Harness) -> None:
        h.plans.gate = asyncio.Event()
        await h.start()
        await h.plan_count(1)
        await h.signal(TableReconciliationSignal.TABLE_MANAGED)
        await eventually(h.state, lambda s: s["signals_handled"] >= h.sent)
        h.plans.gate.set()
        await h.plan_count(2)
        await h.in_flight()
        assert await h.status() == WorkflowExecutionStatus.RUNNING

    _run(scenario, script=lambda _: answers.pop(0))


def test_stop_during_plan_starts_no_child():
    """A stop that arrives while planning starts no child run, and the plan is recorded not started."""

    async def scenario(h: Harness) -> None:
        h.plans.gate = asyncio.Event()
        await h.start()
        await h.plan_count(1)
        await h.signal(TableReconciliationSignal.STOP)
        await eventually(h.state, lambda s: s["stopping"])
        h.plans.gate.set()
        await h.ended()
        assert len(h.plans.requests) == 1
        assert await h.started_children() == {}
        assert _starts(h) == [("not_started", {})]

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_continue_as_new_carries_interval_used_after_plan_failure():
    """Continue as new keeps the retry interval used after a plan failure."""

    async def scenario(h: Harness) -> None:
        await h.start(continue_as_new_after=1)
        await h.plan_count(1)
        h.plans.failures = 1
        await h.env.sleep(timedelta(seconds=610))
        failed = (await h.plan_count(2))[1]
        await h.env.sleep(timedelta(seconds=610))
        third = (await h.plan_count(3))[2]
        gap = datetime.fromisoformat(third["now"]) - datetime.fromisoformat(failed["now"])
        assert timedelta(seconds=600) <= gap < timedelta(seconds=700)

    _run(scenario, script=lambda _: _planned(interval=600))


def test_child_start_failure_keeps_workflow_alive(monkeypatch: pytest.MonkeyPatch):
    """A failure to start the child run clears the in-flight run and keeps the workflow alive."""
    import temporalio.workflow

    real_start = temporalio.workflow.start_child_workflow
    answers = [_planned(COMPACTION), _planned(EXPIRE)]

    async def flaky_start(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        # Decided by the plan in history, so a replay takes the same path.
        if args[1].plan["operations"][0]["operation"] == COMPACTION:
            raise WorkflowAlreadyStartedError(kwargs["id"], args[0])
        return await real_start(*args, **kwargs)

    monkeypatch.setattr(temporalio.workflow, "start_child_workflow", flaky_start)

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.plan_count(1)
        state = await h.settle()
        assert state["in_flight_run_ids"] is None
        assert state["in_flight_started_at"] is None
        assert await h.status() == WorkflowExecutionStatus.RUNNING
        await h.signal(TableReconciliationSignal.POLICY_CHANGED)
        await h.plan_count(2)
        run_ids = await h.in_flight()
        assert (await h.child(run_ids))["plan"] == _planned(EXPIRE)

    _run(
        scenario,
        script=lambda _: answers.pop(0),
        runner=UnsandboxedWorkflowRunner(),
    )


# --- reconciliation records ---


def test_timer_wake_records_schedule():
    """A plan the timer woke is saved with the schedule reason, the plan's time and its policy, nothing to start."""

    async def scenario(h: Harness) -> None:
        await h.start(start_signal=None)
        await h.env.sleep(timedelta(seconds=3700))
        plan = (await h.plan_count(1))[0]
        record = (await h.records(1))[0]
        assert record["reconciliation_id"]
        assert record["table_uuid"] == UUID
        assert record["reconciled_at"] == plan["now"]
        assert record["wake_reasons"] == {"schedule": 1}
        assert record["dry_run"] is False
        assert record["status"] == "planned"
        assert record["skip_reason"] is None
        assert record["run_ids"] == {}
        assert record["plan_start"] == "nothing_to_start"
        assert plan["reconciliation_id"] == record["reconciliation_id"]
        assert h.recorder.starts == []
        assert record["policy_id"] == NIGHTLY_POLICY_ID
        assert record["policy_name"] == "nightly"
        assert record["policy_version"] == 4
        assert record["policy_target"] == {"type": "catalog", "path": ["prod"]}

    _run(scenario, script=lambda _: _planned())


def test_three_catalog_commits_during_a_run_are_recorded_after_it_finishes():
    """Wakes that arrive while a run is in flight are kept and recorded by the plan after it finishes."""
    answers = [_planned(COMPACTION), _planned()]

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        first = (await h.records(1))[0]
        assert first["wake_reasons"] == {"table_managed": 1}
        assert first["run_ids"] == {COMPACTION: run_ids[0]}
        assert (await h.child(run_ids))["run_ids"] == run_ids
        for _ in range(3):
            await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        state = await h.settle()
        assert (state["pending_commits"], state["wake_reasons"]) == (3, {})
        assert len(h.recorded()) == 1
        await h.complete_child(run_ids)
        second = (await h.records(2))[1]
        assert second["wake_reasons"] == {"catalog_commit": 3, "previous_run_finished": 1}
        assert second["reconciliation_id"] != first["reconciliation_id"]
        assert (await h.settle())["wake_reasons"] == {}

    _run(scenario, script=lambda _: answers.pop(0))


def test_reconcile_now_records_reconcile_now():
    """A reconcile now signal plans by the normal rules and records its reason."""

    async def scenario(h: Harness) -> None:
        await h.start(start_signal=None)
        await h.signal(TableReconciliationSignal.RECONCILE_NOW)
        assert (await h.plan_count(1))[0]["manual_operations"] is None
        run_ids = await h.in_flight()
        assert (await h.child(run_ids))["trigger"] == "scheduled"
        record = (await h.records(1))[0]
        assert record["wake_reasons"] == {"reconcile_now": 1}
        assert record["run_ids"] == {COMPACTION: run_ids[0]}

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_dry_run_plan_starts_nothing_and_records():
    """A dry run plan with a due operation starts no run and is recorded as a dry run."""

    async def scenario(h: Harness) -> None:
        await h.start()
        record = (await h.records(1))[0]
        state = await h.settle()
        assert state["in_flight_run_ids"] is None
        assert record["dry_run"] is True
        assert record["run_ids"] == {}
        assert record["plan_start"] == "nothing_to_start"
        assert h.recorder.starts == []

    _run(scenario, script=lambda _: _dry_run())


def test_failed_child_start_records_start_failed(monkeypatch: pytest.MonkeyPatch):
    """A child that cannot be started is recorded as a failed start without a run id."""
    import temporalio.workflow

    async def failing_start(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        raise WorkflowAlreadyStartedError(kwargs["id"], args[0])

    monkeypatch.setattr(temporalio.workflow, "start_child_workflow", failing_start)

    async def scenario(h: Harness) -> None:
        await h.start()
        record = (await h.records(1))[0]
        assert (await h.settle())["in_flight_run_ids"] is None
        assert record["run_ids"] == {}
        assert record["plan_start"] == "start_failed"
        assert h.recorder.starts == [
            {"reconciliation_id": record["reconciliation_id"], "start": "start_failed", "run_ids": {}}
        ]

    _run(scenario, script=lambda _: _planned(COMPACTION), runner=UnsandboxedWorkflowRunner())


def test_missing_table_records_nothing():
    """A plan that finds no maintenance row for the table records nothing and ends the workflow."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.ended()
        assert len(h.plans.requests) == 1
        assert h.plans.saved == {}
        assert h.recorder.starts == []

    _run(scenario, script=lambda _: _skip("dropped", table_found=False))


def test_wake_reasons_survive_continue_as_new():
    """Wake reasons gathered while a run is in flight are carried through continue as new."""
    answers = [_planned(COMPACTION), _planned()]

    async def scenario(h: Harness) -> None:
        handle = await h.start(continue_as_new_after=2)
        first_run = handle.result_run_id
        run_ids = await h.in_flight()
        for _ in range(3):
            await h.signal(TableReconciliationSignal.POLICY_CHANGED)

        async def run_id_now() -> str | None:
            return (await h.client.get_workflow_handle(WORKFLOW_ID).describe()).run_id

        await eventually(run_id_now, lambda r: r != first_run)
        assert (await h.state())["wake_reasons"] == {"policy_changed": 3}
        await h.complete_child(run_ids)
        second = (await h.records(2))[1]
        assert second["wake_reasons"] == {"policy_changed": 3, "previous_run_finished": 1}

    _run(scenario, script=lambda _: answers.pop(0))


def test_failed_record_does_not_stop_the_loop():
    """A record of the start that fails is logged; the run still starts and the next reconciliation is recorded."""
    answers = [_planned(COMPACTION), _planned()]

    async def scenario(h: Harness) -> None:
        h.recorder.failures = 1
        await h.start()
        run_ids = await h.in_flight()
        await h.settle()
        assert [r["plan_start"] for r in h.plans.saved.values()] == ["pending"]
        assert await h.status() == WorkflowExecutionStatus.RUNNING
        await h.complete_child(run_ids)
        record = (await h.records(1))[0]
        assert record["wake_reasons"] == {"previous_run_finished": 1}

    _run(scenario, script=lambda _: answers.pop(0))


def test_reason_arriving_during_a_plan_goes_on_the_next_record():
    """A wake that arrives while a plan runs is recorded by the plan it causes, not the running one."""

    async def scenario(h: Harness) -> None:
        h.plans.gate = asyncio.Event()
        await h.start()
        await h.plan_count(1)
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        await eventually(h.state, lambda s: s["signals_handled"] >= h.sent)
        h.plans.gate.set()
        await h.records(1)
        await h.env.sleep(timedelta(seconds=300))
        first, second = (await h.records(2))[:2]
        assert first["wake_reasons"] == {"table_managed": 1}
        assert second["wake_reasons"] == {"catalog_commit": 1}

    _run(scenario, script=lambda _: _planned())


def test_given_up_run_before_the_plan_timer_is_not_recorded_as_schedule():
    """Giving up a stuck run before the plan timer is due records only the wakes that arrived, not schedule."""
    answers = [_planned(COMPACTION, interval=10**6), _planned(interval=10**6)]

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        await h.env.sleep(OPERATION_BUDGET + timedelta(minutes=1))
        await h.plan_count(2)
        await eventually(h.state, lambda s: s["in_flight_run_ids"] != first and not s["planning"])
        records = await h.records(2)
        assert [r["wake_reasons"] for r in records] == [
            {"table_managed": 1},
            {"catalog_commit": 1, "previous_run_finished": 1},
        ]
        # The child's report during the grace ends the same run: no second count, no extra plan.
        await h.settle()
        assert len(h.plans.requests) == 2
        assert len(h.recorded()) == 2

    _run(scenario, script=lambda _: answers.pop(0) if answers else _planned(interval=10**6))


def test_plan_timer_due_during_a_run_is_counted_once_it_finishes():
    """A plan tick that came due while a run was in flight is counted once, with the run's finish."""
    answers = [_planned(COMPACTION, interval=600), _planned(interval=600)]

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        await h.env.sleep(timedelta(seconds=1900))
        await h.settle()
        await h.complete_child(run_ids)
        second = (await h.records(2))[1]
        assert second["wake_reasons"] == {"previous_run_finished": 1, "schedule": 1}

    _run(scenario, script=lambda _: answers.pop(0) if answers else _planned(interval=600))


def test_give_up_before_the_plan_timer_plans_once_as_previous_run_finished():
    """A stuck run given up before the plan timer ends the run: one plan, recorded with the run it starts."""

    async def scenario(h: Harness) -> None:
        await h.start_carrying(
            schedule_interval_seconds=10**6,
        )
        await eventually(h.state, lambda s: s["in_flight_started_at"])
        await h.env.sleep(OPERATION_BUDGET + CANCEL_GRACE + timedelta(minutes=1))
        run_ids = (await eventually(h.state, lambda s: s["in_flight_run_ids"] not in (None, [GHOST_RUN_ID])))[
            "in_flight_run_ids"
        ]
        [record] = await h.records(1)
        assert record["wake_reasons"] == {"previous_run_finished": 1}
        assert record["run_ids"] == {COMPACTION: run_ids[0]}
        await h.settle()
        assert len(h.plans.requests) == 1

    _run(scenario, script=lambda _: _planned(COMPACTION, interval=10**6))


def test_a_table_that_became_managed_is_checked_at_once():
    """A table that became managed is checked at once, recorded as ``table_managed``."""

    async def scenario(h: Harness) -> None:
        await h.start(start_signal=TableReconciliationSignal.TABLE_MANAGED)
        [record] = await h.records(1)
        assert record["wake_reasons"] == {"table_managed": 1}
        await h.settle()
        assert len(h.plans.requests) == 1

    _run(scenario, script=lambda _: _planned())


def test_a_discovery_scan_checks_nothing():
    """A discovery scan that sees a managed table neither plans nor counts a reason."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.records(1)
        await h.settle()
        await h.signal(TableReconciliationSignal.TABLE_SEEN)
        state = await h.settle()
        assert state["wake_reasons"] == {}
        assert len(h.plans.requests) == 1
        assert len(h.recorded()) == 1

    _run(scenario, script=lambda _: _planned())


def test_catalog_commit_is_still_recorded_as_catalog_commit():
    """A table update from the catalog is recorded as a catalog commit."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.records(1)
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        await h.env.sleep(timedelta(seconds=300))
        second = (await h.records(2))[1]
        assert second["wake_reasons"] == {"catalog_commit": 1}

    _run(scenario, script=lambda _: _planned())


def test_a_discovery_scan_starts_a_missing_workflow_without_a_check():
    """Signal-with-start on a discovery scan starts the missing workflow, which first checks at its schedule."""

    async def scenario(h: Harness) -> None:
        await h.start(start_signal=TableReconciliationSignal.TABLE_SEEN)
        state = await h.settle()
        assert state["wake_reasons"] == {}
        assert h.plans.requests == []
        await h.env.sleep(timedelta(seconds=3600))
        [first] = await h.records(1)
        assert first["wake_reasons"] == {"schedule": 1}

    _run(scenario, script=lambda _: _planned())


def test_a_discovery_scan_after_stop_cancels_the_stop():
    """A discovery scan after ``stop`` supersedes it, the same as a catalog commit, and counts no reason."""

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        await h.signal(TableReconciliationSignal.STOP)
        await h.signal(TableReconciliationSignal.TABLE_SEEN)
        state = await h.settle()
        assert (state["stopping"], state["wake_reasons"]) == (False, {})
        await h.complete_child(first)
        second = (await h.records(2))[1]
        assert second["wake_reasons"] == {"previous_run_finished": 1}
        assert await h.status() == WorkflowExecutionStatus.RUNNING

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_reconciliation_passes_the_plan_deadline_to_the_run():
    """The run gets the attempt deadline the plan carries from the worker setting."""

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        assert (await h.child(run_ids))["attempt_deadline_seconds"] == 120

    _run(scenario, script=lambda _: {**_planned(COMPACTION), "attempt_deadline_seconds": 120})


SHORT_DEADLINE_BUDGET = TableMaintenanceAttemptPolicy(
    attempt_deadline=timedelta(seconds=120)
).operation_worst_case() + (timedelta(hours=1))


def test_in_flight_bound_follows_the_plan_deadline():
    """A run planned with a short attempt deadline is given up after that deadline's worst case, not six hours'."""

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        await h.env.sleep(SHORT_DEADLINE_BUDGET - timedelta(minutes=1))
        assert (await h.settle())["in_flight_run_ids"] == first
        await h.env.sleep(timedelta(minutes=2))
        await h.plan_count(2)
        assert await h.child_status(first) == WorkflowExecutionStatus.CANCELED

    _run(scenario, script=lambda _: {**_planned(COMPACTION, interval=10**6), "attempt_deadline_seconds": 120})


def test_reconciliation_passes_the_plan_max_attempts_to_the_run():
    """The run gets the attempts per operation the plan carries from the worker setting."""

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        assert (await h.child(run_ids))["max_attempts"] == 5

    _run(scenario, script=lambda _: {**_planned(COMPACTION), "max_attempts": 5})


LONG_RETRY_BUDGET = TableMaintenanceAttemptPolicy(
    max_attempts=5, attempt_deadline=timedelta(seconds=120)
).operation_worst_case() + (timedelta(hours=1))


def test_in_flight_bound_follows_the_plan_max_attempts():
    """A run planned with more attempts is given up after their worst case, not after three attempts'."""

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        await h.env.sleep(LONG_RETRY_BUDGET - timedelta(minutes=1))
        assert (await h.settle())["in_flight_run_ids"] == first
        await h.env.sleep(timedelta(minutes=2))
        await h.plan_count(2)
        assert await h.child_status(first) == WorkflowExecutionStatus.CANCELED

    _run(
        scenario,
        script=lambda _: {
            **_planned(COMPACTION, interval=10**6),
            "attempt_deadline_seconds": 120,
            "max_attempts": 5,
        },
    )


@pytest.mark.parametrize(
    ("missing", "named"),
    [("in_flight_started_at", "start time"), ("in_flight_workflow_id", "workflow id")],
)
def test_a_carried_run_in_flight_needs_its_start_time_and_workflow_id(missing: str, named: str):
    """A run carried in flight without its start time or workflow id fails the workflow, naming what is missing.

    Continue-as-new carries both with the run ids, so an input without one was not written by this
    workflow; it is refused instead of given a deadline or a give-up it never had.
    """

    async def scenario(h: Harness) -> None:
        carried = {
            "in_flight_run_ids": [GHOST_RUN_ID],
            "in_flight_workflow_id": GONE_CHILD_ID,
            "in_flight_started_at": (await h.env.get_current_time()).isoformat(),
            "in_flight_operation_count": 1,
        }
        del carried[missing]
        handle = await h.start(start_signal=None, **carried)
        with pytest.raises(WorkflowFailureError) as failed:
            await asyncio.wait_for(handle.result(), timeout=REAL_TIMEOUT_SECONDS)
        assert named in str(failed.value.cause)
        assert isinstance(failed.value.cause, ApplicationError)
        assert failed.value.cause.non_retryable
        assert h.plans.requests == []

    _run(scenario)


def test_carried_in_flight_run_keeps_its_attempt_deadline():
    """Continue-as-new carries the in-flight run's attempt deadline, so its bound does not change."""

    async def scenario(h: Harness) -> None:
        await h.start_carrying(
            in_flight_attempt_deadline_seconds=120,
        )
        state = await eventually(h.state, lambda s: s["in_flight_started_at"])
        await h.env.sleep(SHORT_DEADLINE_BUDGET - timedelta(minutes=1))
        assert (await h.settle())["in_flight_run_ids"] == [GHOST_RUN_ID]
        await h.env.sleep(CANCEL_GRACE + timedelta(minutes=2))
        await h.plan_count(1)
        await h.idle_after(state)

    _run(scenario, script=lambda _: _planned())


def test_in_flight_bound_includes_the_fencing_bound():
    """Each attempt's fencing bound is part of the budget: a run is still awaited past the bound without it."""

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        without_fencing = 3 * (timedelta(hours=24) + timedelta(hours=6)) + timedelta(minutes=3) + timedelta(hours=1)
        await h.env.sleep(without_fencing + timedelta(minutes=30))
        assert (await h.settle())["in_flight_run_ids"] == first
        assert len(h.plans.requests) == 1
        assert OPERATION_BUDGET == without_fencing + 3 * timedelta(minutes=15)

    _run(scenario, script=lambda _: _planned(COMPACTION, interval=10**6))


def test_reconciliation_passes_the_plan_queue_wait_limit_to_the_run():
    """The run gets the queue wait limit the plan carries from the worker setting."""

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        assert (await h.child(run_ids))["queue_wait_limit_seconds"] == 600

    _run(scenario, script=lambda _: {**_planned(COMPACTION), "queue_wait_limit_seconds": 600})


SHORT_QUEUE_BUDGET = TableMaintenanceAttemptPolicy(
    attempt_deadline=timedelta(seconds=120), queue_wait_limit=timedelta(seconds=600)
).operation_worst_case() + (timedelta(hours=1))


def test_give_up_waits_for_queue_wait_plus_deadline():
    """A run is given up after every attempt's queue wait limit and deadline, as the plan carried them."""

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        assert SHORT_QUEUE_BUDGET == 3 * timedelta(seconds=600 + 120 + 900) + timedelta(minutes=3, hours=1)
        await h.env.sleep(SHORT_QUEUE_BUDGET - timedelta(minutes=1))
        assert (await h.settle())["in_flight_run_ids"] == first
        await h.env.sleep(timedelta(minutes=2))
        await h.plan_count(2)
        assert await h.child_status(first) == WorkflowExecutionStatus.CANCELED

    _run(
        scenario,
        script=lambda _: {
            **_planned(COMPACTION, interval=10**6),
            "attempt_deadline_seconds": 120,
            "queue_wait_limit_seconds": 600,
        },
    )


def test_carried_in_flight_run_keeps_its_queue_wait_limit():
    """Continue-as-new carries the in-flight run's queue wait limit, so its bound does not change."""

    async def scenario(h: Harness) -> None:
        await h.start_carrying(
            in_flight_attempt_deadline_seconds=120,
            in_flight_queue_wait_limit_seconds=600,
        )
        state = await eventually(h.state, lambda s: s["in_flight_started_at"])
        await h.env.sleep(SHORT_QUEUE_BUDGET - timedelta(minutes=1))
        assert (await h.settle())["in_flight_run_ids"] == [GHOST_RUN_ID]
        await h.env.sleep(CANCEL_GRACE + timedelta(minutes=2))
        await h.plan_count(1)
        await h.idle_after(state)

    _run(scenario, script=lambda _: _planned())


def test_continue_as_new_carries_the_in_flight_queue_wait_limit():
    """A carried run in flight across another continue-as-new is still given up on its queue wait limit."""

    async def scenario(h: Harness) -> None:
        handle = await h.start_carrying(
            in_flight_attempt_deadline_seconds=120,
            in_flight_queue_wait_limit_seconds=600,
            continue_as_new_after=2,
        )
        first_run = handle.result_run_id
        state = await eventually(h.state, lambda s: s["in_flight_started_at"])
        for _ in range(3):
            await h.signal(TableReconciliationSignal.POLICY_CHANGED)

        async def run_id_now() -> str | None:
            return (await h.client.get_workflow_handle(WORKFLOW_ID).describe()).run_id

        await eventually(run_id_now, lambda r: r != first_run)
        h.sent = 0
        assert (await h.settle())["in_flight_run_ids"] == [GHOST_RUN_ID]
        await h.env.sleep(SHORT_QUEUE_BUDGET - timedelta(minutes=1))
        assert (await h.settle())["in_flight_run_ids"] == [GHOST_RUN_ID]
        await h.env.sleep(CANCEL_GRACE + timedelta(minutes=2))
        await h.plan_count(1)
        await h.idle_after(state)

    _run(scenario, script=lambda _: _planned())


def test_run_and_reconciliation_ids_survive_replay():
    """The run and reconciliation ids are the ones the application issued, and every workflow task replays them.

    With no workflow cached, the worker rebuilds the workflow from its history on
    every task, so the plan, the child start and the record (each in a later task
    than the issue) read the issued ids back from the recorded local activities:
    each was issued once, they agree, and the history replays cleanly under the sandbox.
    """

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        record = (await h.records(1))[0]
        assert h.ids.run_ids == [run_ids]
        assert len(set(run_ids)) == 2
        assert h.ids.reconciliation_ids == [record["reconciliation_id"]]
        assert record["run_ids"] == dict(zip((COMPACTION, EXPIRE), run_ids, strict=True))
        assert (await h.child(run_ids))["run_ids"] == run_ids
        history = await h.client.get_workflow_handle(WORKFLOW_ID).fetch_history()
        await Replayer(workflows=[TableReconciliationWorkflow]).replay_workflow(history)

    _run(scenario, script=lambda _: _planned(COMPACTION, EXPIRE), max_cached_workflows=0)


# --- the plan's runs are created before the child starts ---

START_FAILED = "the table's maintenance workflow could not be started"


COMPACTION_CONTENT = {"operation": COMPACTION, "target_file_size_bytes": 1024, "options": {}, "partitions": []}
EXPIRY_CONTENT = {"operation": EXPIRE, "older_than": "2026-10-23T08:00:00+08:00", "retain_last": 1, "options": {}}


def _planned_with_parameters() -> dict[str, Any]:
    """Return a plan of a compaction and an expiry, each carrying the job content built for it."""
    plan = _planned(COMPACTION, EXPIRE)
    plan["operations"] = [
        {"operation": COMPACTION, "content": COMPACTION_CONTENT, "start_size": "M"},
        {"operation": EXPIRE, "content": EXPIRY_CONTENT},
    ]
    return {**plan, "priority": "P1"}


async def _commands(h: Harness) -> list[str]:
    """Return the activities the reconciliation scheduled and the children it started, in history order."""
    history = await h.client.get_workflow_handle(WORKFLOW_ID).fetch_history()
    issued: list[str] = []
    for event in history.events:
        if event.HasField("activity_task_scheduled_event_attributes"):
            issued.append(event.activity_task_scheduled_event_attributes.activity_type.name)
        elif event.HasField("start_child_workflow_execution_initiated_event_attributes"):
            issued.append("start_child")
    return issued


def test_the_plans_runs_are_created_at_once_before_the_child_starts():
    """One create holds every run of the plan, in plan order with its job content, before the child is started.

    The runs share the table, the child's workflow id, the trigger, the plan's priority and one time, and the
    record links each operation to the run created for it.
    """

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        record = (await h.records(1))[0]
        assert len(h.runs.created) == 1
        created = h.runs.created[0]
        assert created["runs"] == [
            {"run_id": run_ids[0], "operation": COMPACTION, "content": COMPACTION_CONTENT},
            {"run_id": run_ids[1], "operation": EXPIRE, "content": EXPIRY_CONTENT},
        ]
        assert (created["table_uuid"], created["execution_ref"]) == (UUID, CHILD_ID)
        assert (created["trigger"], created["priority"]) == ("scheduled", "P1")
        assert datetime.fromisoformat(created["now"]) >= datetime.fromisoformat(record["reconciled_at"])
        commands = await _commands(h)
        assert commands.index("create_maintenance_runs") < commands.index("start_child")
        assert record["run_ids"] == {COMPACTION: run_ids[0], EXPIRE: run_ids[1]}
        assert record["plan_start"] == "started"
        assert h.runs.skips == []

    _run(scenario, script=lambda _: _planned_with_parameters())


def test_a_manual_plans_runs_are_created_as_manual_runs():
    """The runs of a plan a manual trigger called for are created with the manual trigger."""

    async def scenario(h: Harness) -> None:
        await h.start(start_signal=TableReconciliationSignal.TRIGGER_NOW)
        await h.in_flight()
        assert h.runs.created[0]["trigger"] == "manual"

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_a_failed_create_starts_no_child_and_links_no_run():
    """When the plan's runs cannot be created no child starts, and the record says the start failed, with no run."""

    async def scenario(h: Harness) -> None:
        h.runs.create_failures = 1
        await h.start()
        record = (await h.records(1))[0]
        state = await h.settle()
        assert record["run_ids"] == {}
        assert record["plan_start"] == "start_failed"
        assert state["in_flight_run_ids"] is None
        assert await h.started_children() == {}
        assert h.runs.skips == []
        assert await h.scheduled_activities() == [
            "reconcile_table",
            "create_maintenance_runs",
            "record_reconciliation_start",
        ]

    _run(scenario, script=lambda _: _planned(COMPACTION, EXPIRE))


def test_a_failed_create_keeps_the_manual_trigger():
    """A manual trigger whose runs could not be created stays pending for the next plan, as a refused start does."""

    async def scenario(h: Harness) -> None:
        h.runs.create_failures = 1
        await h.start(start_signal=TableReconciliationSignal.TRIGGER_NOW)
        await h.records(1)
        assert (await h.settle())["pending_manual"] == []

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_a_child_that_cannot_start_skips_the_runs_created_for_it(monkeypatch: pytest.MonkeyPatch):
    """Runs created for a child that is refused its start are skipped, saying why, and none is linked."""
    import temporalio.workflow

    async def failing_start(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        raise WorkflowAlreadyStartedError(kwargs["id"], args[0])

    monkeypatch.setattr(temporalio.workflow, "start_child_workflow", failing_start)

    async def scenario(h: Harness) -> None:
        await h.start()
        record = (await h.records(1))[0]
        await h.settle()
        created = [run["run_id"] for run in h.runs.created[0]["runs"]]
        assert len(created) == 2
        assert [(s["run_ids"], s["reason"]) for s in h.runs.skips] == [(created, START_FAILED)]
        assert (record["run_ids"], record["plan_start"]) == ({}, "start_failed")
        assert await h.scheduled_activities() == [
            "reconcile_table",
            "create_maintenance_runs",
            "skip_maintenance_runs",
            "record_reconciliation_start",
        ]

    _run(scenario, script=lambda _: _planned(COMPACTION, EXPIRE), runner=UnsandboxedWorkflowRunner())


def test_a_failed_skip_after_a_refused_start_is_logged_and_the_record_still_written(monkeypatch: pytest.MonkeyPatch):
    """A skip that fails after a refused start does not stop the reconciliation from recording the failed start."""
    import temporalio.workflow

    async def failing_start(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        raise WorkflowAlreadyStartedError(kwargs["id"], args[0])

    monkeypatch.setattr(temporalio.workflow, "start_child_workflow", failing_start)

    async def scenario(h: Harness) -> None:
        h.runs.skip_failures = 1
        await h.start()
        record = (await h.records(1))[0]
        assert len(h.runs.skips) == 1
        assert (record["run_ids"], record["plan_start"]) == ({}, "start_failed")

    _run(scenario, script=lambda _: _planned(COMPACTION), runner=UnsandboxedWorkflowRunner())


# --- whole-table compaction, without compaction candidates ---


def test_plan_is_not_asked_for_a_run_id():
    """The plan claims nothing for the run it starts, so it is not told the run id."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.in_flight()
        assert "run_id" not in h.plans.requests[0]

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_unstarted_run_releases_nothing(monkeypatch: pytest.MonkeyPatch):
    """A run that cannot be started is recorded as such and nothing is handed back, whatever its plan carried."""
    import temporalio.workflow

    async def failing_start(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        raise WorkflowAlreadyStartedError(kwargs["id"], args[0])

    monkeypatch.setattr(temporalio.workflow, "start_child_workflow", failing_start)

    async def scenario(h: Harness) -> None:
        await h.start()
        record = (await h.records(1))[0]
        assert record["plan_start"] == "start_failed"
        await h.settle()
        assert await h.scheduled_activities() == [
            "reconcile_table",
            "create_maintenance_runs",
            "skip_maintenance_runs",
            "record_reconciliation_start",
        ]

    _run(scenario, script=lambda _: _planned(COMPACTION), runner=UnsandboxedWorkflowRunner())


def test_stop_during_plan_releases_nothing():
    """A plan not started because the workflow is stopping creates and starts nothing: only its start is recorded."""

    async def scenario(h: Harness) -> None:
        h.plans.gate = asyncio.Event()
        await h.start()
        await h.plan_count(1)
        await h.signal(TableReconciliationSignal.STOP)
        await eventually(h.state, lambda s: s["stopping"])
        h.plans.gate.set()
        await h.ended()
        assert await h.scheduled_activities() == ["reconcile_table", "record_reconciliation_start"]

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_a_long_run_in_flight_still_blocks_planning():
    """However long a run takes, nothing is planned until it ends or is given up."""

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        await h.env.sleep(timedelta(hours=21))
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        state = await h.settle()
        assert state["in_flight_run_ids"] == run_ids
        assert len(h.plans.requests) == 1

    _run(scenario, script=lambda _: _planned(COMPACTION, EXPIRE))


def _first_plan_with(flag: str, **stub: Any) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Plan a compaction carrying the stub flag ``flag`` (and ``stub``) first, then the manual operations asked for."""

    def answer(request: dict[str, Any]) -> dict[str, Any]:
        if request["manual_operations"]:
            return _planned(*request["manual_operations"])
        return {**_planned(COMPACTION), flag: True, **stub}

    return answer


def test_manual_trigger_raised_on_a_run_that_reports_meanwhile_is_planned_after_it(monkeypatch: pytest.MonkeyPatch):
    """A run that reports while its raise is on the way keeps the manual trigger pending, to be planned next.

    The raise's delivery is held, inside the workflow, until the run's report was handled, so the
    report always lands while the signal is awaited.
    """
    import temporalio.workflow

    real_handle = temporalio.workflow.get_external_workflow_handle

    class HeldRaiseHandle:
        def __init__(self, workflow_id: str) -> None:
            self._handle = real_handle(workflow_id)

        async def signal(self, name: str, arg: Any = None) -> None:  # noqa: ANN401
            await self._handle.signal(name, arg)
            if name == TableMaintenanceSignal.RAISE_PRIORITY:
                reconciliation = temporalio.workflow.instance()
                await temporalio.workflow.wait_condition(lambda: reconciliation.state()["in_flight_run_ids"] is None)

        async def cancel(self) -> None:
            await self._handle.cancel()

    monkeypatch.setattr(temporalio.workflow, "get_external_workflow_handle", HeldRaiseHandle)

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE], "priority": "P1"})
        child = await h.child_handle(first)

        async def raises() -> list[str | None]:
            return await child.query("raises")

        await eventually(raises, lambda r: r == ["P1"])
        await h.complete_child(first)
        plan = (await h.plan_count(2))[1]
        assert (plan["manual_operations"], plan["manual_priority"]) == ([EXPIRE], "P1")
        assert (await h.records(2))[1]["wake_reasons"] == {"manual_run": 1, "previous_run_finished": 1}

    _run(
        scenario,
        script=lambda r: _planned(*(r["manual_operations"] or [COMPACTION])),
        runner=UnsandboxedWorkflowRunner(),
    )


def test_manual_trigger_whose_raise_the_run_left_unapplied_is_planned_after_it():
    """A raise the run received but never applied gives the manual trigger back once the run reports."""

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE], "priority": "P0"})
        child = await h.child_handle(first)

        async def raises() -> list[str | None]:
            return await child.query("raises")

        await eventually(raises, lambda r: r == ["P0"])
        state = await eventually(h.state, lambda s: s["pending_manual"] is None)
        assert (state["raised_manual"], state["raised_manual_priority"]) == ([EXPIRE], "P0")
        await h.complete_child(first)
        plan = (await h.plan_count(2))[1]
        assert (plan["manual_operations"], plan["manual_priority"]) == ([EXPIRE], "P0")
        second = (await h.records(2))[1]
        assert second["wake_reasons"] == {"manual_run": 1, "previous_run_finished": 1}
        assert second["plan_start"] == "started"
        run = await eventually(h.state, lambda s: s["in_flight_run_ids"] not in (None, first))
        assert run["raised_manual"] is None
        assert (await h.child(run["in_flight_run_ids"]))["trigger"] == "manual"

    _run(scenario, script=_first_plan_with("stub_leaves_raises_unapplied", stub_lingers_seconds=1))


def test_an_applied_raise_plans_no_manual_run_after_the_run():
    """A raise the run applied leaves nothing to plan for the trigger once the run reports."""

    async def scenario(h: Harness) -> None:
        await h.start_with_a_gone_child(raised_manual=[EXPIRE], raised_manual_priority="P0")
        await h.report_gone_child(unapplied_raise=False)
        plan = (await h.plan_count(1))[0]
        assert (plan["manual_operations"], plan["manual_priority"]) == (None, None)
        assert (await h.records(1))[0]["wake_reasons"] == {"previous_run_finished": 1}

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_continue_as_new_carries_the_raised_manual_trigger():
    """The trigger a raise consumed is carried through continue as new and given back if the raise went unapplied."""

    async def scenario(h: Harness) -> None:
        handle = await h.start_with_a_gone_child(
            continue_as_new_after=2, raised_manual=[EXPIRE], raised_manual_priority="P1"
        )
        first_run = handle.result_run_id
        await h.signal(TableReconciliationSignal.POLICY_CHANGED)
        await h.settle()
        for _ in range(2):
            await h.signal(TableReconciliationSignal.POLICY_CHANGED)

        async def run_id_now() -> str | None:
            return (await h.client.get_workflow_handle(WORKFLOW_ID).describe()).run_id

        await eventually(run_id_now, lambda r: r != first_run)
        state = await h.state()
        assert (state["raised_manual"], state["raised_manual_priority"]) == ([EXPIRE], "P1")
        await h.report_gone_child(unapplied_raise=True)
        plan = (await h.plan_count(1))[0]
        assert (plan["manual_operations"], plan["manual_priority"]) == ([EXPIRE], "P1")

    _run(scenario, script=lambda r: _planned(*(r["manual_operations"] or [COMPACTION])))


LINGERS = timedelta(minutes=3)


def test_next_run_waits_for_the_reporting_run_to_close():
    """A run that stays open a while after it reported is waited for; the next run then starts under the same id."""

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        await h.complete_child(first)
        await h.plan_count(2)
        state = await h.state()
        assert (state["closing_workflow_id"], len(h.recorded())) == (CHILD_ID, 1)
        await h.env.sleep(LINGERS + timedelta(seconds=30))
        second = await eventually(h.state, lambda s: s["in_flight_run_ids"] not in (None, first))
        records = await h.records(2)
        assert [r["plan_start"] for r in records[:2]] == ["started", "started"]
        assert (await h.child(second["in_flight_run_ids"]))["run_ids"] == second["in_flight_run_ids"]
        assert second["closing_workflow_id"] is None

    _run(scenario, script=lambda _: {**_planned(COMPACTION), "stub_lingers_seconds": int(LINGERS.total_seconds())})


def test_stop_while_the_last_run_closes_starts_nothing():
    """A stop that arrives while the next run waits for the last one to close starts no run: recorded not started."""

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        await h.complete_child(first)
        await h.plan_count(2)
        assert (await h.state())["closing_workflow_id"] == CHILD_ID
        await h.signal(TableReconciliationSignal.STOP)
        await eventually(h.state, lambda s: s["stopping"])
        await h.env.sleep(LINGERS + timedelta(seconds=30))
        await h.ended()
        assert [r["plan_start"] for r in h.recorded()] == ["started", "not_started"]
        assert tuple(first) in await h.started_children()
        assert len(await h.started_children()) == 1

    _run(scenario, script=lambda _: {**_planned(COMPACTION), "stub_lingers_seconds": int(LINGERS.total_seconds())})


def test_refused_start_keeps_the_manual_trigger_pending():
    """A manual trigger whose run could not be started stays pending for the next plan."""

    async def scenario(h: Harness) -> None:
        await h.client.start_workflow(
            TABLE_MAINTENANCE_WORKFLOW,
            TableMaintenanceWorkflowInput(
                run_ids=[OTHER_RUN_ID],
                table_uuid=UUID,
                parent_workflow_id="elsewhere",
                trigger="manual",
                plan=_planned(),
                attempt_deadline_seconds=21600,
                max_attempts=3,
                queue_wait_limit_seconds=86400,
            ),
            id=CHILD_ID,
            task_queue=TASK_QUEUE,
        )
        await h.start(start_signal=TableReconciliationSignal.TRIGGER_NOW)
        record = (await h.records(1))[0]
        assert record["plan_start"] == "start_failed"
        state = await h.settle()
        assert state["pending_manual"] == []
        assert len(h.plans.requests) == 1

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_next_run_after_a_run_that_never_closes_is_refused():
    """A reported run still open past the closing bound is waited for no longer; its start is refused."""

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        await h.complete_child(first)
        await h.env.sleep(CLOSING_BOUND + timedelta(minutes=1))
        record = (await h.records(2))[1]
        assert record["plan_start"] == "start_failed"
        assert (await h.settle())["closing_workflow_id"] is None

    _run(scenario, script=lambda _: {**_planned(COMPACTION), "stub_lingers_seconds": 7200})


def test_carried_closing_run_is_waited_for_before_the_next_start():
    """A closing run carried through continue as new is looked up until it closed, then the next run starts."""

    async def scenario(h: Harness) -> None:
        await h.client.start_workflow(
            TABLE_MAINTENANCE_WORKFLOW,
            TableMaintenanceWorkflowInput(
                run_ids=[OTHER_RUN_ID],
                table_uuid=UUID,
                parent_workflow_id="elsewhere",
                trigger="manual",
                plan=_planned(),
                attempt_deadline_seconds=21600,
                max_attempts=3,
                queue_wait_limit_seconds=86400,
            ),
            id=CHILD_ID,
            task_queue=TASK_QUEUE,
        )
        await h.start(closing_workflow_id=CHILD_ID)
        await h.env.sleep(timedelta(minutes=1))
        assert h.recorded() == []
        assert (await h.state())["closing_workflow_id"] == CHILD_ID
        await h.client.get_workflow_handle(CHILD_ID).signal("complete")
        await h.env.sleep(timedelta(seconds=30))
        record = (await h.records(1))[0]
        assert record["plan_start"] == "started"

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_a_run_whose_child_closes_without_reporting_is_treated_as_finished():
    """A child that closes without reporting ends its run at once, long before the give-up, and gives the trigger back.

    The run's raise consumed a manual trigger; with no report there is no telling whether the raise
    was applied, so the next plan is that manual run.
    """

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        first_plan = (await h.plan_count(1))[0]
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE], "priority": "P0"})
        await eventually(h.state, lambda s: s["raised_manual"] == [EXPIRE])
        await h.complete_child(first)
        second = (await h.plan_count(2))[1]
        assert (second["manual_operations"], second["manual_priority"]) == ([EXPIRE], "P0")
        gap = datetime.fromisoformat(second["now"]) - datetime.fromisoformat(first_plan["now"])
        assert gap < timedelta(hours=1)
        assert (await h.records(2))[1]["wake_reasons"] == {"manual_run": 1, "previous_run_finished": 1}
        run = await eventually(h.state, lambda s: s["in_flight_run_ids"] not in (None, first))
        assert (await h.child(run["in_flight_run_ids"]))["trigger"] == "manual"

    _run(scenario, script=_first_plan_with("stub_skips_report"))


def test_continue_as_new_carries_the_closing_run():
    """A run that reported but whose close no start has awaited yet is carried through a real continue as new.

    The run reports, the next plan has nothing to start, and the loop then continues as new: the next
    execution's input names the closing run. The child closes before the continue-as-new.
    """
    answers = iter([_planned(COMPACTION)])

    async def scenario(h: Harness) -> None:
        handle = await h.start(continue_as_new_after=3)
        first_run = handle.result_run_id
        first = await h.in_flight()
        await h.complete_child(first)
        await h.plan_count(2)

        async def child_status() -> WorkflowExecutionStatus | None:
            return await h.child_status(first)

        await eventually(child_status, lambda s: s == WorkflowExecutionStatus.COMPLETED)
        assert (await h.settle())["closing_workflow_id"] == CHILD_ID
        await h.signal(TableReconciliationSignal.POLICY_CHANGED)

        async def run_id_now() -> str | None:
            return (await h.client.get_workflow_handle(WORKFLOW_ID).describe()).run_id

        await eventually(run_id_now, lambda r: r != first_run)
        assert (await h.run_input())["closing_workflow_id"] == CHILD_ID

    _run(scenario, script=lambda _: next(answers, _planned()))


def test_carried_closing_run_still_open_past_the_bound_is_started_anyway():
    """A closing run carried through continue as new, still open past the closing bound, is looked up no longer.

    The start is then tried, refused because that run still holds the table's workflow id, and
    recorded as a failed start.
    """

    async def scenario(h: Harness) -> None:
        await h.client.start_workflow(
            TABLE_MAINTENANCE_WORKFLOW,
            TableMaintenanceWorkflowInput(
                run_ids=[OTHER_RUN_ID],
                table_uuid=UUID,
                parent_workflow_id="elsewhere",
                trigger="manual",
                plan=_planned(),
                attempt_deadline_seconds=21600,
                max_attempts=3,
                queue_wait_limit_seconds=86400,
            ),
            id=CHILD_ID,
            task_queue=TASK_QUEUE,
        )
        await h.start(closing_workflow_id=CHILD_ID)
        await h.env.sleep(CLOSING_BOUND - timedelta(minutes=1))
        assert h.recorded() == []
        await h.env.sleep(timedelta(minutes=2))
        record = (await h.records(1))[0]
        assert record["plan_start"] == "start_failed"
        assert (await h.settle())["closing_workflow_id"] is None
        assert (await h.client.get_workflow_handle(CHILD_ID).query("started_with"))["run_ids"] == [OTHER_RUN_ID]

    _run(scenario, script=lambda _: _planned(COMPACTION))


async def _raise_on_the_first_run(h: Harness) -> list[str]:
    """Start the first child, raise it with a manual P0 trigger and return its run ids once the raise is consumed."""
    await h.start()
    first = await h.in_flight()
    await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE], "priority": "P0"})
    state = await eventually(h.state, lambda s: s["pending_manual"] is None and s["raised_manual"] is not None)
    assert (state["raised_manual"], state["raised_manual_priority"]) == ([EXPIRE], "P0")
    return first


def test_a_given_up_run_that_reports_gives_its_raised_trigger_back():
    """A run given up and cancelled stopped its work, so even its clean report gives the raised trigger back."""

    async def scenario(h: Harness) -> None:
        first = await _raise_on_the_first_run(h)
        await h.env.sleep(OPERATION_BUDGET + timedelta(minutes=1))
        plan = (await h.plan_count(2))[1]
        assert (plan["manual_operations"], plan["manual_priority"]) == ([EXPIRE], "P0")
        assert await h.child_status(first) == WorkflowExecutionStatus.CANCELED
        assert (await h.records(2))[1]["wake_reasons"] == {"manual_run": 1, "previous_run_finished": 1}

    _run(scenario, script=lambda _: _planned(COMPACTION, interval=10**6))


def test_a_given_up_run_that_never_reports_gives_its_raised_trigger_back():
    """A run given up whose child closes without reporting gives the raised trigger back when it is forgotten."""
    plan = {**_planned(COMPACTION, interval=10**6), "stub_ignores_cancel": True}

    async def scenario(h: Harness) -> None:
        first = await _raise_on_the_first_run(h)
        await h.env.sleep(OPERATION_BUDGET + timedelta(minutes=5))
        assert (await h.settle())["in_flight_run_ids"] == first
        await (await h.child_handle(first)).terminate()
        await h.env.sleep(timedelta(minutes=12))
        second = (await h.plan_count(2))[1]
        assert (second["manual_operations"], second["manual_priority"]) == ([EXPIRE], "P0")

    _run(scenario, script=lambda _: plan)


def test_a_run_closing_unreported_just_before_a_continue_as_new_is_ended_not_carried():
    """A run whose child closes without reporting right before the loop continues as new is ended, not carried.

    The record of the plan that started the run closes its child (which does not report) and waits until
    the reconciliation's history shows the close, so the closed child is there when the loop reaches its
    continue-as-new check.
    """
    closed: list[list[str]] = []

    async def scenario(h: Harness) -> None:
        async def close_the_first_run(request: dict[str, Any]) -> None:
            run_ids = request.get("run_ids")
            if not run_ids or closed:
                return
            closed.append(list(run_ids.values()))
            await (await h.child_handle(closed[0])).signal("complete")

            async def closed_in_history() -> bool:
                history = await h.client.get_workflow_handle(WORKFLOW_ID).fetch_history()
                return any(e.HasField("child_workflow_execution_completed_event_attributes") for e in history.events)

            await eventually(closed_in_history, bool)

        h.recorder.hook = close_the_first_run
        handle = await h.start(continue_as_new_after=1)

        async def run_id_now() -> str | None:
            return (await h.client.get_workflow_handle(WORKFLOW_ID).describe()).run_id

        await eventually(run_id_now, lambda r: r != handle.result_run_id)
        carried = await h.run_input()
        assert closed
        assert carried["in_flight_run_ids"] != closed[0]

    _run(scenario, script=_first_plan_with("stub_skips_report"))


_LOOKED_UP: list[str] = []


@activity.defn(name=TableReconciliationActivity.GET_WORKFLOW_RUNNING)
async def _always_running(request: dict[str, Any]) -> dict[str, Any]:
    """Answer every workflow lookup as still running, keeping the workflow ids looked up."""
    _LOOKED_UP.append(request["workflow_id"])
    return {"running": True}


def test_manual_trigger_to_a_carried_run_still_running_stays_pending():
    """A raise that cannot reach a carried run whose workflow still runs keeps the trigger pending and the run.

    The lookup after the failed raise finds the workflow running, so the run is not forgotten and
    nothing is planned until it reports.
    """
    _LOOKED_UP.clear()

    async def scenario(h: Harness) -> None:
        await h.start_with_a_gone_child()
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE], "priority": "P1"})

        async def looked_up() -> list[str]:
            return list(_LOOKED_UP)

        assert await eventually(looked_up, bool) == [GONE_CHILD_ID]
        state = await h.settle()
        assert (state["pending_manual"], state["pending_manual_priority"]) == ([EXPIRE], "P1")
        assert state["in_flight_run_ids"] == [GHOST_RUN_ID]
        assert state["raised_manual"] is None
        assert h.plans.requests == []
        await h.report_gone_child()
        plan = (await h.plan_count(1))[0]
        assert (plan["manual_operations"], plan["manual_priority"]) == ([EXPIRE], "P1")

    _run(scenario, script=lambda r: _planned(*(r["manual_operations"] or [COMPACTION])), lookup=_always_running)


DEBOUNCE = timedelta(seconds=300)


def _window_opened_at(state: dict[str, Any], debounce: timedelta = DEBOUNCE) -> datetime:
    """Return when the open commit window of ``state`` opened: its end less the debounce."""
    return datetime.fromisoformat(state["commit_window_closes_at"]) - debounce


def _reconciled_at(record: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(record["reconciled_at"])


def test_commits_inside_the_window_make_one_check():
    """The first commit opens a window; commits inside it join it without moving its end, and one check follows."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.records(1)
        await h.settle()
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        opened = await h.settle()
        for _ in range(2):
            await h.env.sleep(timedelta(seconds=60))
            await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        joined = await h.settle()
        assert joined["commit_window_closes_at"] == opened["commit_window_closes_at"]
        assert (joined["pending_commits"], joined["wake_reasons"]) == (3, {})
        await h.env.sleep(timedelta(seconds=170))
        await h.settle()
        assert len(h.recorded()) == 1
        await h.env.sleep(timedelta(seconds=20))
        second = (await h.records(2))[1]
        assert second["wake_reasons"] == {"catalog_commit": 3}
        assert _within_a_second(_reconciled_at(second) - _window_opened_at(opened), 300)
        closed = await h.settle()
        assert (closed["commit_window_closes_at"], closed["pending_commits"]) == (None, 0)

    _run(scenario, script=lambda _: _planned())


def test_a_table_written_every_minute_is_checked_every_window():
    """A commit every minute never starves the table: each window closes on time and is checked."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.records(1)
        await h.settle()
        first_commit_at: datetime | None = None
        for _ in range(11):
            await h.signal(TableReconciliationSignal.TABLE_UPDATED)
            state = await h.settle()
            if first_commit_at is None:
                first_commit_at = _window_opened_at(state)
            await h.env.sleep(timedelta(seconds=60))
        assert first_commit_at is not None
        records = await h.records(3)
        assert len(records) == 3
        gaps = [_reconciled_at(r) - first_commit_at for r in records[1:]]
        assert timedelta(seconds=300) <= gaps[0] < timedelta(seconds=305)
        assert timedelta(seconds=600) <= gaps[1] < timedelta(seconds=610)
        assert all(set(r["wake_reasons"]) == {"catalog_commit"} for r in records[1:])
        assert records[1]["wake_reasons"]["catalog_commit"] == 5

    _run(scenario, script=lambda _: _planned())


def test_thirty_commits_in_one_window_record_thirty():
    """Every commit of a window is counted in the one check that closes it."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.records(1)
        await h.settle()
        for _ in range(30):
            await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        assert (await h.settle())["pending_commits"] == 30
        await h.env.sleep(timedelta(seconds=310))
        second = (await h.records(2))[1]
        assert second["wake_reasons"] == {"catalog_commit": 30}
        await h.settle()
        assert len(h.recorded()) == 2

    _run(scenario, script=lambda _: _planned())


def test_commits_are_ignored_without_catalog_commit():
    """With no ``catalog_commit`` in the policy a commit opens no window, counts nothing and plans nothing."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.records(1)
        await h.settle()
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        state = await h.settle()
        assert (state["commit_window_closes_at"], state["pending_commits"], state["wake_reasons"]) == (None, 0, {})
        assert state["catalog_commit_debounce_seconds"] is None
        await h.env.sleep(timedelta(seconds=3000))
        assert (await h.settle())["wake_reasons"] == {}
        assert len(h.plans.requests) == 1
        assert len(h.recorded()) == 1

    _run(scenario, script=lambda _: _planned(debounce=None))


def test_a_commit_after_stop_cancels_it_without_catalog_commit():
    """A commit cancels a pending ``stop`` (R31) even when the policy has no ``catalog_commit``."""

    async def scenario(h: Harness) -> None:
        await h.start()
        first = await h.in_flight()
        await h.signal(TableReconciliationSignal.STOP)
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        state = await h.settle()
        assert (state["stopping"], state["pending_commits"]) == (False, 0)
        await h.complete_child(first)
        await h.plan_count(2)
        assert await h.status() == WorkflowExecutionStatus.RUNNING

    _run(scenario, script=lambda _: _planned(COMPACTION, debounce=None))


def test_another_check_takes_the_open_window():
    """A check for another reason before the window closes counts its commits, and the window's end plans nothing."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.records(1)
        await h.settle()
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        await h.settle()
        await h.signal(TableReconciliationSignal.RECONCILE_NOW)
        second = (await h.records(2))[1]
        assert second["wake_reasons"] == {"catalog_commit": 1, "reconcile_now": 1}
        state = await h.settle()
        assert (state["commit_window_closes_at"], state["pending_commits"]) == (None, 0)
        await h.env.sleep(timedelta(seconds=400))
        await h.settle()
        assert len(h.plans.requests) == 2
        assert len(h.recorded()) == 2

    _run(scenario, script=lambda _: _planned())


def test_a_window_closing_during_a_run_is_checked_after_it():
    """A window that closes while a run is in flight is counted and checked once the run finishes."""
    answers = [_planned(COMPACTION), _planned()]

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        await h.settle()
        await h.env.sleep(timedelta(seconds=400))
        state = await h.settle()
        assert state["in_flight_run_ids"] == run_ids
        assert len(h.plans.requests) == 1
        await h.complete_child(run_ids)
        second = (await h.records(2))[1]
        assert second["wake_reasons"] == {"catalog_commit": 1, "previous_run_finished": 1}

    _run(scenario, script=lambda _: answers.pop(0) if answers else _planned())


def test_the_window_survives_continue_as_new():
    """Continue-as-new carries the open window's end and its commits; the check still runs at the original end."""

    async def scenario(h: Harness) -> None:
        await h.start(continue_as_new_after=1)
        await h.records(1)
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        carried = await eventually(h.run_input, lambda i: i.get("commit_window_closes_at") is not None)
        assert (carried["pending_commits"], carried["catalog_commit_debounce_seconds"]) == (1, 300)
        state = await h.state()
        assert (state["commit_window_closes_at"], state["pending_commits"]) == (carried["commit_window_closes_at"], 1)
        await h.env.sleep(timedelta(seconds=310))
        second = (await h.records(2))[1]
        assert second["wake_reasons"] == {"catalog_commit": 1}
        assert _within_a_second(_reconciled_at(second) - _window_opened_at(carried), 300)

    _run(scenario, script=lambda _: _planned())


def test_a_zero_debounce_checks_at_once():
    """A zero debounce closes the window as it opens: the commit is checked at once."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.records(1)
        await h.settle()
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        second = (await h.records(2))[1]
        assert second["wake_reasons"] == {"catalog_commit": 1}

    _run(scenario, script=lambda _: _planned(debounce=0))


def test_the_first_plan_waits_the_default_debounce():
    """Before its first plan the workflow assumes the platform default's five minute debounce."""

    async def scenario(h: Harness) -> None:
        await h.start(start_signal=TableReconciliationSignal.TABLE_UPDATED)
        state = await h.settle()
        assert (state["catalog_commit_debounce_seconds"], state["pending_commits"]) == (300, 1)
        await h.env.sleep(timedelta(seconds=290))
        await h.settle()
        assert h.plans.requests == []
        await h.env.sleep(timedelta(seconds=20))
        [record] = await h.records(1)
        assert record["wake_reasons"] == {"catalog_commit": 1}
        assert _within_a_second(_reconciled_at(record) - _window_opened_at(state), 300)

    _run(scenario, script=lambda _: _planned())


def test_the_schedule_interval_comes_from_the_plan():
    """The next scheduled check comes the plan's schedule interval later, and the state reports it."""

    async def scenario(h: Harness) -> None:
        await h.start()
        first = (await h.plan_count(1))[0]
        state = await h.settle()
        assert (state["schedule_interval_seconds"], state["catalog_commit_debounce_seconds"]) == (300, 60)
        assert "reconcile_interval_seconds" not in state
        await h.env.sleep(timedelta(seconds=310))
        second = (await h.plan_count(2))[1]
        assert _within_a_second(datetime.fromisoformat(second["now"]) - datetime.fromisoformat(first["now"]), 300)
        assert (await h.records(2))[1]["wake_reasons"] == {"schedule": 1}

    _run(scenario, script=lambda _: _planned(interval=300, debounce=60))


def test_a_failed_plan_keeps_the_schedule_and_the_debounce():
    """A plan that fails keeps the schedule interval and the debounce the last plan set.

    It drops the commits of the window it took, and the next commit opens a fresh window.
    """

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.records(1)
        await h.settle()
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        await h.settle()
        h.plans.failures = 1
        await h.signal(TableReconciliationSignal.RECONCILE_NOW)
        await h.plan_count(2)
        state = await h.settle()
        assert (state["schedule_interval_seconds"], state["catalog_commit_debounce_seconds"]) == (600, 60)
        assert (state["commit_window_closes_at"], state["pending_commits"], state["wake_reasons"]) == (None, 0, {})
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        opened = await h.settle()
        assert opened["pending_commits"] == 1
        await h.env.sleep(timedelta(seconds=70))
        second = (await h.records(2))[1]
        assert second["wake_reasons"] == {"catalog_commit": 1}
        assert _within_a_second(_reconciled_at(second) - _window_opened_at(opened, timedelta(seconds=60)), 60)

    _run(scenario, script=lambda _: _planned(interval=600, debounce=60))


def test_a_manual_run_leaves_the_open_window_to_close_on_its_own():
    """A manual plan looks only at the requested operations, so the window it finds open closes and checks normally."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.records(1)
        await h.settle()
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        opened = await h.settle()
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [EXPIRE]})
        second = (await h.records(2))[1]
        assert second["wake_reasons"] == {"manual_run": 1}
        state = await h.settle()
        assert (state["commit_window_closes_at"], state["pending_commits"]) == (opened["commit_window_closes_at"], 1)
        await h.env.sleep(timedelta(seconds=310))
        third = (await h.records(3))[2]
        assert third["wake_reasons"] == {"catalog_commit": 1}
        assert _within_a_second(_reconciled_at(third) - _window_opened_at(opened), 300)

    _run(scenario, script=lambda _: _planned())


def test_a_plan_without_catalog_commit_drops_the_window_a_commit_opened_during_it():
    """A commit during a plan that answers no debounce opens a window the plan then drops: nothing is checked."""
    answers = [_planned()]

    async def scenario(h: Harness) -> None:
        h.plans.gate = asyncio.Event()
        await h.start()
        await h.plan_count(1)
        await h.signal(TableReconciliationSignal.TABLE_UPDATED)
        during = await eventually(h.state, lambda s: s["signals_handled"] >= h.sent)
        assert during["pending_commits"] == 1
        answers[0] = _planned(debounce=None)
        h.plans.gate.set()
        await h.records(1)
        state = await h.settle()
        assert (state["commit_window_closes_at"], state["pending_commits"]) == (None, 0)
        await h.env.sleep(timedelta(seconds=400))
        await h.settle()
        assert len(h.plans.requests) == 1

    _run(scenario, script=lambda _: answers[0])


def test_a_plan_of_three_operations_starts_one_child_with_three_runs():
    """A plan of three operations starts one child with a distinct run id per operation, and records each link."""

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        assert len(run_ids) == 3
        assert len(set(run_ids)) == 3
        assert run_ids == h.ids.run_ids[0]
        assert (await h.child(run_ids))["run_ids"] == run_ids
        [record] = await h.records(1)
        assert record["run_ids"] == dict(zip((COMPACTION, EXPIRE, ORPHANS), run_ids, strict=True))
        assert record["plan_start"] == "started"

    _run(scenario, script=lambda _: _planned(COMPACTION, EXPIRE, ORPHANS))


def test_a_report_naming_other_runs_is_ignored():
    """A report whose run ids are not exactly the runs in flight, even only some of them, leaves them in flight."""

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        await h.signal(
            TableReconciliationSignal.MAINTENANCE_FINISHED,
            {"run_ids": [OTHER_RUN_ID], "record_failures": 0, "unapplied_raise": False, "raises_received": 0},
        )
        await h.signal(
            TableReconciliationSignal.MAINTENANCE_FINISHED,
            {"run_ids": run_ids[:1], "record_failures": 0, "unapplied_raise": False, "raises_received": 0},
        )
        await h.signal(TableReconciliationSignal.MAINTENANCE_FINISHED, {"record_failures": 0})
        state = await h.settle()
        assert state["in_flight_run_ids"] == run_ids
        assert len(h.plans.requests) == 1
        await h.signal(
            TableReconciliationSignal.MAINTENANCE_FINISHED,
            {"run_ids": run_ids, "record_failures": 0, "unapplied_raise": False, "raises_received": 0},
        )
        await h.plan_count(2)

    _run(scenario, script=lambda _: _planned(COMPACTION, EXPIRE))


def test_the_runs_in_flight_survive_continue_as_new():
    """The runs in flight are carried, all of them in order, into the input of the next execution."""

    async def scenario(h: Harness) -> None:
        handle = await h.start(continue_as_new_after=2)
        first_run = handle.result_run_id
        before = await eventually(h.state, lambda s: s["in_flight_run_ids"])
        for _ in range(4):
            await h.signal(TableReconciliationSignal.POLICY_CHANGED)

        async def run_id_now() -> str | None:
            return (await h.client.get_workflow_handle(WORKFLOW_ID).describe()).run_id

        await eventually(run_id_now, lambda r: r != first_run)
        carried = await h.run_input()
        assert len(before["in_flight_run_ids"]) == 2
        assert carried["in_flight_run_ids"] == before["in_flight_run_ids"]
        assert (await h.state())["in_flight_run_ids"] == before["in_flight_run_ids"]

    _run(scenario, script=lambda _: _planned(COMPACTION, EXPIRE))


def test_a_child_that_did_not_start_links_no_run():
    """A child whose start is refused links no run: the record names no run ids and says the start failed."""

    async def scenario(h: Harness) -> None:
        await h.client.start_workflow(
            TABLE_MAINTENANCE_WORKFLOW,
            TableMaintenanceWorkflowInput(
                run_ids=[OTHER_RUN_ID],
                table_uuid=UUID,
                parent_workflow_id="elsewhere",
                trigger="manual",
                plan=_planned(COMPACTION),
                attempt_deadline_seconds=21600,
                max_attempts=3,
                queue_wait_limit_seconds=86400,
            ),
            id=CHILD_ID,
            task_queue=TASK_QUEUE,
        )
        await h.start()
        [record] = await h.records(1)
        assert (record["run_ids"], record["plan_start"]) == ({}, "start_failed")
        assert (await h.settle())["in_flight_run_ids"] is None

    _run(scenario, script=lambda _: _planned(COMPACTION, EXPIRE))


def test_a_stop_during_the_create_skips_the_created_runs_and_starts_no_child():
    """A stop that arrives while the plan's runs are created starts no child, skips those runs: not started."""

    async def scenario(h: Harness) -> None:
        async def creates() -> int:
            return len(h.runs.created)

        h.runs.create_gate = asyncio.Event()
        await h.start()
        await eventually(creates, lambda n: n == 1)
        await h.signal(TableReconciliationSignal.STOP)
        await eventually(h.state, lambda s: s["stopping"])
        h.runs.create_gate.set()
        await h.ended()
        run_ids = [run["run_id"] for run in h.runs.created[0]["runs"]]
        assert [(skip["run_ids"], skip["reason"]) for skip in h.runs.skips] == [
            (run_ids, "the reconciliation stopped before the table's maintenance workflow started")
        ]
        assert await h.started_children() == {}
        assert _starts(h) == [("not_started", {})]

    _run(scenario, script=lambda _: _planned(COMPACTION))


# --- the ids come from local activities, which leave no gap a signal can slip through ---


async def _id_requests(h: Harness, kind: str, count: int = 1) -> None:
    """Wait until the workflow has asked for ``count`` ids of ``kind``."""

    async def probe() -> int:
        return h.ids.requests.count(kind)

    await eventually(probe, lambda n: n >= count)


def test_a_manual_trigger_sent_while_the_reconciliation_id_is_issued_is_planned_by_that_pass():
    """A trigger that arrives while the pass waits for its id is the pass's own: it plans the manual run at once."""

    async def scenario(h: Harness) -> None:
        h.ids.reconciliation_gate = asyncio.Event()
        await h.start()
        await _id_requests(h, "reconciliation_id")
        await h.signal(TableReconciliationSignal.TRIGGER_NOW, {"operations": [COMPACTION]})
        await eventually(h.state, lambda s: s["signals_handled"] >= h.sent)
        h.ids.reconciliation_gate.set()
        [request] = await h.plan_count(1)
        assert request["manual_operations"] == [COMPACTION]

    _run(scenario)


def test_a_stop_while_the_run_ids_are_issued_creates_no_run():
    """A stop that arrives while the plan's run ids are issued creates no run and starts no child: not started."""

    async def scenario(h: Harness) -> None:
        h.ids.run_ids_gate = asyncio.Event()
        await h.start()
        await _id_requests(h, "run_ids")
        await h.signal(TableReconciliationSignal.STOP)
        await eventually(h.state, lambda s: s["stopping"])
        h.ids.run_ids_gate.set()
        await h.ended()
        assert h.runs.created == []
        assert h.runs.skips == []
        assert await h.started_children() == {}
        assert _starts(h) == [("not_started", {})]

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_a_cancel_while_an_id_is_issued_cancels_the_workflow():
    """Cancelling the workflow while it waits for an id ends it cancelled, not failed, like any other activity."""

    async def scenario(h: Harness) -> None:
        h.ids.reconciliation_gate = asyncio.Event()
        handle = await h.start()
        await _id_requests(h, "reconciliation_id")
        await handle.cancel()
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        assert (await handle.describe()).status == WorkflowExecutionStatus.CANCELED

    _run(scenario)


# --- the reconcile saves the reconciliation; the workflow records only what became of its start ---


def test_the_reconcile_request_carries_the_pass_id_and_its_wake_reasons():
    """Each pass sends reconcile_table its issued reconciliation id, its time and the reasons that woke it."""

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.in_flight()
        [request] = await h.plan_count(1)
        assert request["reconciliation_id"] == h.ids.reconciliation_ids[0]
        assert request["wake_reasons"] == {"table_managed": 1}
        assert request["table_uuid"] == UUID
        assert "now" in request

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_a_plan_dropped_while_stopping_is_recorded_not_started():
    """A plan with operations given up because the workflow is stopping records its start as not started."""

    async def scenario(h: Harness) -> None:
        h.plans.gate = asyncio.Event()
        await h.start()
        [request] = await h.plan_count(1)
        await h.signal(TableReconciliationSignal.STOP)
        await eventually(h.state, lambda s: s["stopping"])
        h.plans.gate.set()
        await h.ended()
        assert h.recorder.starts == [
            {"reconciliation_id": request["reconciliation_id"], "start": "not_started", "run_ids": {}}
        ]

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_a_started_plan_records_its_run_ids():
    """A plan whose child started records its start as started, with the run of each planned operation."""

    async def scenario(h: Harness) -> None:
        await h.start()
        run_ids = await h.in_flight()
        [request] = await h.plan_count(1)
        await h.records(1)
        assert h.recorder.starts == [
            {
                "reconciliation_id": request["reconciliation_id"],
                "start": "started",
                "run_ids": {COMPACTION: run_ids[0], EXPIRE: run_ids[1]},
            }
        ]

    _run(scenario, script=lambda _: _planned(COMPACTION, EXPIRE))


def test_a_refused_start_records_start_failed():
    """A plan whose runs could not be created records its start as start failed, with no run."""

    async def scenario(h: Harness) -> None:
        h.runs.create_failures = 1
        await h.start()
        [request] = await h.plan_count(1)
        [record] = await h.records(1)
        assert record["reconciliation_id"] == request["reconciliation_id"]
        assert h.recorder.starts == [
            {"reconciliation_id": request["reconciliation_id"], "start": "start_failed", "run_ids": {}}
        ]

    _run(scenario, script=lambda _: _planned(COMPACTION))


def test_a_plan_with_nothing_to_start_records_no_start():
    """A plan of no operation, a dry run and a skip leave no start to record."""
    answers = [_planned(), _dry_run(), _skip("unmanaged")]

    async def scenario(h: Harness) -> None:
        await h.start()
        await h.plan_count(1)
        await h.signal(TableReconciliationSignal.RECONCILE_NOW)
        await h.plan_count(2)
        await h.signal(TableReconciliationSignal.RECONCILE_NOW)
        await h.ended()
        assert len(h.plans.requests) == 3
        assert h.recorder.starts == []
        assert [r["plan_start"] for r in h.recorded()] == ["nothing_to_start"] * 3

    _run(scenario, script=lambda _: answers.pop(0))
