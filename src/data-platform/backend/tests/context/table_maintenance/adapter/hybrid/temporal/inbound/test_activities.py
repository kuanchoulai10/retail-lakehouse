"""Test that each activity calls its use case with the right input."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from temporalio.exceptions import ApplicationError

from context.table_maintenance.adapter.hybrid.temporal.inbound.activities import (
    TableDiscoveryActivities,
    TableMaintenanceActivities,
    TableReconciliationActivities,
)
from context.table_maintenance.application.exceptions import NotFoundError
from context.table_maintenance.application.port.inbound.table import (
    SyncDiscoveredTablesUseCaseInput,
)
from context.table_maintenance.application.port.inbound.table_maintenance_run import (
    CancelTableMaintenanceRunUseCaseInput,
    CancelTableMaintenanceRunUseCaseOutput,
    SkipTableMaintenanceRunUseCaseInput,
    SkipTableMaintenanceRunUseCaseOutput,
)
from context.table_maintenance.application.port.inbound.table_reconciliation import (
    ListTableReconciliationsUseCaseInput,
    ReconcileTableUseCaseInput,
    RecordReconciliationStartUseCaseInput,
)
from context.table_maintenance.application.service.table_maintenance_run import (
    GetMaintenanceJobProcessesService,
)
from context.table_maintenance.application.service.table_reconciliation import (
    ListTableReconciliationsService,
    RecordReconciliationStartService,
)
from tests.context.table_maintenance.adapter.hybrid.temporal.inbound.runs_repo_with_one_run import (
    runs_repo_with_one_run,
)
from tests.context.table_maintenance.adapter.hybrid.temporal.inbound.table_maintenance_activities_with_fakes import (  # noqa: E501
    table_maintenance_activities_with_fakes,
)
from tests.context.table_maintenance.adapter.hybrid.temporal.inbound.table_reconciliation_activities_with_fakes import (  # noqa: E501
    table_reconciliation_activities_with_fakes,
)
from tests.context.table_maintenance.adapter.hybrid.temporal.inbound.use_case_fakes import (
    GOLD_POLICY_ID,
    FakeCancel,
    FakeCreateRuns,
    FakeDelete,
    FakeRaisePriority,
    FakeReconcile,
    FakeRecordResult,
    FakeRecordRunning,
    FakeRecordStart,
    FakeSkip,
    FakeStatus,
    FakeSubmit,
    FakeSync,
)
from tests.context.table_maintenance.fakes.in_memory_table_maintenance_policies_repo import (
    InMemoryTableMaintenancePoliciesRepo,
)
from tests.context.table_maintenance.fakes.in_memory_table_reconciliations_repo import (
    InMemoryTableReconciliationsRepo,
)
from tests.context.table_maintenance.fakes.saved_reconciliation import saved_reconciliation
from tests.context.table_maintenance.fakes.scripted_read_maintenance_job_processes_gateway import (
    ScriptedReadMaintenanceJobProcessesGateway,
)
from tests.context.table_maintenance.planned_record_fields import PLANNED_RECORD_FIELDS

RUN_1 = "mr-00000000000000000000000001"
RUN_9 = "mr-00000000000000000000000009"
REC_1 = "rc-00000000000000000000000001"
NIGHTLY_POLICY_ID = "mp-00000000000000000000000004"

NOW = "2026-10-24T01:02:03+00:00"
NOW_DT = datetime(2026, 10, 24, 1, 2, 3, tzinfo=UTC)


def _reconcile(
    attempt_deadline_seconds: int = 21600,
    max_attempts: int = 3,
    queue_wait_limit_seconds: int = 86400,
) -> tuple[TableReconciliationActivities, dict]:
    fakes = {
        "reconcile": FakeReconcile(),
        "record_start": FakeRecordStart(),
    }
    activities = table_reconciliation_activities_with_fakes(
        reconcile=fakes["reconcile"],
        record_start=fakes["record_start"],
        attempt_deadline_seconds=attempt_deadline_seconds,
        max_attempts=max_attempts,
        queue_wait_limit_seconds=queue_wait_limit_seconds,
    )
    return activities, fakes


def _maintain(submit: FakeSubmit | None = None) -> tuple[TableMaintenanceActivities, dict]:
    fakes = {
        "submit": submit or FakeSubmit(),
        "status": FakeStatus(),
        "delete": FakeDelete(),
        "pods_gateway": ScriptedReadMaintenanceJobProcessesGateway(),
        "record_running": FakeRecordRunning(),
        "raise_priority": FakeRaisePriority(),
    }
    activities = table_maintenance_activities_with_fakes(
        submit=fakes["submit"],
        status=fakes["status"],
        delete=fakes["delete"],
        pods=GetMaintenanceJobProcessesService(runs_repo_with_one_run(RUN_1), fakes["pods_gateway"]),
        record_running=fakes["record_running"],
        raise_priority=fakes["raise_priority"],
        callback_base_url="http://cp:8000",
    )
    return activities, fakes


COMPACTION_CONTENT = {
    "operation": "rewrite_data_files",
    "target_file_size_bytes": 536870912,
    "options": {"strategy": "binpack", "min_input_files": 5},
    "partitions": [
        {
            "spec": {
                "spec_id": 1,
                "fields": [
                    {
                        "field_id": 1000,
                        "name": "region",
                        "source_column": "region",
                        "source_type": "string",
                        "transform": "identity",
                    }
                ],
            },
            "values": [["eu"], ["us"]],
        }
    ],
}
EXPIRY_CONTENT = {
    "operation": "expire_snapshots",
    "older_than": "2026-10-17T01:02:03Z",
    "retain_last": 3,
    "options": {},
}


WORKFLOW_RECONCILE_REQUEST = {
    "reconciliation_id": REC_1,
    "table_uuid": "u1",
    "now": NOW,
    "wake_reasons": {"catalog_commit": 2, "manual_run": 1},
    "manual_operations": ["expire_snapshots", "rewrite_manifests"],
    "manual_priority": "P1",
}


def test_reconcile_passes_the_pass_and_returns_dict():
    """The reconcile activity passes the pass's id, table, time, reasons and manual run, and returns a dict."""
    activities, fakes = _reconcile()
    result = activities.reconcile_table(dict(WORKFLOW_RECONCILE_REQUEST))
    request = fakes["reconcile"].requests[0]
    assert (request.reconciliation_id, request.table_uuid, request.now) == (REC_1, "u1", NOW_DT)
    assert request.wake_reasons == {"catalog_commit": 2, "manual_run": 1}
    assert (request.manual_operations, request.manual_priority) == (("expire_snapshots", "rewrite_manifests"), "P1")
    assert result == {
        "recorded": True,
        "status": "planned",
        "reason": None,
        "schedule_interval_seconds": 3600,
        "catalog_commit_debounce_seconds": 300,
        "table_name": "iceberg.sales.orders",
        "operations": [
            {
                "operation": "rewrite_data_files",
                "content": {
                    "operation": "rewrite_data_files",
                    "target_file_size_bytes": 536870912,
                    "options": {"strategy": "binpack"},
                    "partitions": [],
                },
                "start_size": "S",
            }
        ],
        "dry_run": False,
        "table_found": True,
        "policy_id": GOLD_POLICY_ID,
        "policy_name": "gold",
        "policy_version": 3,
        "policy_target": {"type": "namespace", "path": ["iceberg", "sales"]},
        "priority": "P3",
        "attempt_deadline_seconds": 21600,
        "max_attempts": 3,
        "queue_wait_limit_seconds": 86400,
    }
    assert json.loads(json.dumps(result)) == result


def test_reconcile_input_is_built_from_the_payload_the_reconciliation_workflow_sends():
    """The reconcile input reads the workflow's payload as sent: an ISO time, a dict of reasons, a list."""
    built = ReconcileTableUseCaseInput.from_primitives(WORKFLOW_RECONCILE_REQUEST)

    assert built == ReconcileTableUseCaseInput(
        reconciliation_id=REC_1,
        table_uuid="u1",
        now=NOW_DT,
        wake_reasons={"catalog_commit": 2, "manual_run": 1},
        manual_operations=("expire_snapshots", "rewrite_manifests"),
        manual_priority="P1",
    )


def test_reconcile_input_takes_a_scheduled_payload_without_a_manual_run():
    """A scheduled pass's payload names no manual operations and no manual priority."""
    built = ReconcileTableUseCaseInput.from_primitives(
        {
            "reconciliation_id": REC_1,
            "table_uuid": "u1",
            "now": NOW,
            "wake_reasons": {"schedule": 1},
            "manual_operations": None,
            "manual_priority": None,
        }
    )

    assert built == ReconcileTableUseCaseInput(
        reconciliation_id=REC_1, table_uuid="u1", now=NOW_DT, wake_reasons={"schedule": 1}
    )


def test_reconcile_activity_ignores_a_key_a_newer_workflow_sends():
    """During a rolling deploy a newer workflow may send a key this worker does not know; the reconcile still runs."""
    activities, fakes = _reconcile()

    activities.reconcile_table({**WORKFLOW_RECONCILE_REQUEST, "priority_hint": "high"})

    assert fakes["reconcile"].requests == [ReconcileTableUseCaseInput.from_primitives(WORKFLOW_RECONCILE_REQUEST)]


def test_reconcile_activity_refuses_a_payload_it_cannot_build_without_retry():
    """A reconcile payload whose time is not an ISO string fails the activity at once."""
    activities, fakes = _reconcile()

    with pytest.raises(ApplicationError) as caught:
        activities.reconcile_table({**WORKFLOW_RECONCILE_REQUEST, "now": 5})

    assert caught.value.non_retryable
    assert caught.value.type == "InvariantViolation"
    assert fakes["reconcile"].requests == []


def test_reconcile_carries_the_worker_run_settings():
    """The plan tells the run its attempt deadline, attempts and queue wait limit, from the worker settings."""
    activities, _ = _reconcile(attempt_deadline_seconds=120, max_attempts=5, queue_wait_limit_seconds=600)

    result = activities.reconcile_table(dict(WORKFLOW_RECONCILE_REQUEST))

    assert (result["attempt_deadline_seconds"], result["max_attempts"], result["queue_wait_limit_seconds"]) == (
        120,
        5,
        600,
    )


WORKFLOW_RECORD_START_REQUEST = {
    "reconciliation_id": REC_1,
    "start": "started",
    "run_ids": {"rewrite_data_files": RUN_1},
}


def test_record_start_passes_every_field_and_returns_dict():
    """The record start activity passes the reconciliation id, its start and its runs to the use case."""
    activities, fakes = _reconcile()
    result = activities.record_reconciliation_start(dict(WORKFLOW_RECORD_START_REQUEST))
    assert fakes["record_start"].requests == [
        RecordReconciliationStartUseCaseInput(
            reconciliation_id=REC_1, start="started", run_ids={"rewrite_data_files": RUN_1}
        )
    ]
    assert result == {"recorded": True}


def test_a_recorded_start_reaches_the_saved_reconciliation():
    """The start the workflow records, through Temporal's JSON and the activity, lists the started run."""
    activities, _ = _reconcile()
    repo = InMemoryTableReconciliationsRepo()
    saved_reconciliation(repo, reconciliation_id=REC_1, table_uuid="u1", run_ids={})
    activities._record_start = RecordReconciliationStartService(repo)  # noqa: SLF001

    payload = json.loads(json.dumps(WORKFLOW_RECORD_START_REQUEST))
    assert activities.record_reconciliation_start(payload) == {"recorded": True}
    assert activities.record_reconciliation_start(payload) == {"recorded": False}

    (listed,) = (
        ListTableReconciliationsService(repo, InMemoryTableMaintenancePoliciesRepo())
        .execute(ListTableReconciliationsUseCaseInput(table_uuid="u1"))
        .items
    )
    assert listed.plan_start == "started"
    assert [(a.operation, a.run_id) for a in listed.assessments] == [("rewrite_data_files", RUN_1)]


def test_record_start_activity_refuses_a_start_it_does_not_know_without_retry():
    """A start the use case does not take fails the activity at once."""
    activities, fakes = _reconcile()

    with pytest.raises(ApplicationError) as caught:
        activities.record_reconciliation_start({**WORKFLOW_RECORD_START_REQUEST, "start": "maybe"})

    assert caught.value.non_retryable
    assert fakes["record_start"].requests == []


def test_submit_injects_the_result_report_base_url():
    """The submit activity adds the callback base URL; the where clauses and arguments come from the run."""
    activities, fakes = _maintain()
    result = activities.submit_maintenance_operation(
        {
            "run_id": RUN_1,
            "operation": "rewrite_data_files",
            "attempt": 2,
            "size": "S",
            "now": NOW,
        }
    )
    request = fakes["submit"].requests[0]
    assert request.run_id == RUN_1
    assert request.operation == "rewrite_data_files"
    assert request.attempt == 2
    assert request.result_report_base_url == "http://cp:8000"
    assert request.now == NOW_DT
    assert result == {"job_name": "app-1"}


def test_submit_activity_passes_the_size():
    """The submit activity passes the attempt's size to the use case."""
    activities, fakes = _maintain()
    activities.submit_maintenance_operation(
        {
            "run_id": RUN_1,
            "operation": "rewrite_data_files",
            "attempt": 2,
            "now": NOW,
            "size": "M",
        }
    )
    assert fakes["submit"].requests[0].size == "M"


def test_submit_input_requires_a_size():
    """A submit request names the size of its attempt, as the maintenance workflow always sends one."""
    activities, fakes = _maintain()
    with pytest.raises(ApplicationError) as caught:
        activities.submit_maintenance_operation(
            {
                "run_id": RUN_1,
                "operation": "rewrite_data_files",
                "attempt": 1,
                "now": NOW,
            }
        )
    assert caught.value.type == "InvariantViolation"
    assert "size" in str(caught.value)
    assert fakes["submit"].requests == []


def test_submit_translates_not_found_to_non_retryable():
    """A not found error from submit becomes a non-retryable application error."""
    activities, _ = _maintain(FakeSubmit(NotFoundError("no run")))
    with pytest.raises(ApplicationError) as caught:
        activities.submit_maintenance_operation(
            {
                "run_id": RUN_1,
                "operation": "rewrite_data_files",
                "attempt": 1,
                "size": "S",
                "now": NOW,
            }
        )
    assert caught.value.non_retryable
    assert caught.value.type == "NotFoundError"


def test_submit_keeps_other_errors_retryable():
    """Other errors from submit propagate unchanged so Temporal retries them."""
    activities, _ = _maintain(FakeSubmit(RuntimeError("k8s down")))
    with pytest.raises(RuntimeError, match="k8s down"):
        activities.submit_maintenance_operation(
            {
                "run_id": RUN_1,
                "operation": "rewrite_data_files",
                "attempt": 1,
                "size": "S",
                "now": NOW,
            }
        )


def test_status_passes_the_attempt_triple():
    """The status activity passes the run, operation and attempt to the use case and returns its state."""
    activities, fakes = _maintain()
    request = {"run_id": RUN_9, "operation": "expire_snapshots", "attempt": 3}
    assert activities.get_maintenance_job_status(request) == {
        "state": "FAILED",
        "error": "oom",
        "started_running_at": None,
    }
    status_request = fakes["status"].requests[0]
    assert (
        status_request.run_id,
        status_request.operation,
        status_request.attempt,
    ) == (
        RUN_9,
        "expire_snapshots",
        3,
    )


def test_delete_passes_the_attempt_triple():
    """The delete activity passes the run, operation and attempt to the use case and returns them."""
    activities, fakes = _maintain()
    result = activities.delete_maintenance_job({"run_id": RUN_1, "operation": "expire_snapshots", "attempt": 2})
    request = fakes["delete"].requests[0]
    assert (request.run_id, request.operation, request.attempt) == (
        RUN_1,
        "expire_snapshots",
        2,
    )
    assert result == {
        "run_id": RUN_1,
        "operation": "expire_snapshots",
        "attempt": 2,
    }


def test_get_maintenance_job_processes_activity_returns_live_pod_names():
    """The pods activity passes the attempt triple through and returns the names of its live pods."""
    activities, fakes = _maintain()
    fakes["pods_gateway"].set_live_processes(RUN_1, "rewrite_data_files", 2, "driver", "exec-1")

    result = activities.get_maintenance_job_processes(
        {"run_id": RUN_1, "operation": "rewrite_data_files", "attempt": 2}
    )

    assert result == {"live_processes": ["driver", "exec-1"]}
    assert [(c.run_id, c.operation, c.attempt) for c in fakes["pods_gateway"].calls] == [
        (RUN_1, "rewrite_data_files", 2)
    ]


def test_create_runs_activity_hands_the_use_case_the_plans_runs_and_returns_their_ids():
    """The create runs activity builds its input from the payload, every run in order, and returns the run ids."""
    create = FakeCreateRuns()
    activities = table_reconciliation_activities_with_fakes(create_runs=create)
    result = activities.create_maintenance_runs(
        {
            "table_uuid": "u1",
            "execution_ref": "wf-r1",
            "trigger": "scheduled",
            "priority": "P1",
            "now": NOW,
            "runs": [
                {"run_id": RUN_1, "operation": "rewrite_data_files", "content": COMPACTION_CONTENT},
                {"run_id": RUN_9, "operation": "expire_snapshots", "content": EXPIRY_CONTENT},
            ],
        }
    )
    request = create.requests[0]
    assert (request.table_uuid, request.execution_ref, request.trigger, request.priority, request.now) == (
        "u1",
        "wf-r1",
        "scheduled",
        "P1",
        NOW_DT,
    )
    assert [(r.run_id, r.operation) for r in request.runs] == [
        (RUN_1, "rewrite_data_files"),
        (RUN_9, "expire_snapshots"),
    ]
    assert [r.content for r in request.runs] == [COMPACTION_CONTENT, EXPIRY_CONTENT]
    assert result == {"run_ids": [RUN_1, RUN_9]}


def test_create_runs_activity_refuses_a_payload_without_a_priority():
    """A create payload that names no priority is refused without retry and creates nothing."""
    create = FakeCreateRuns()
    activities = table_reconciliation_activities_with_fakes(create_runs=create)
    with pytest.raises(ApplicationError) as caught:
        activities.create_maintenance_runs(
            {
                "table_uuid": "u1",
                "execution_ref": "wf-r1",
                "trigger": "scheduled",
                "now": NOW,
                "runs": [{"run_id": RUN_1, "operation": "expire_snapshots"}],
            }
        )
    assert (caught.value.type, caught.value.non_retryable) == ("InvariantViolation", True)
    assert create.requests == []


def test_skip_runs_activity_skips_each_run_with_the_reason_and_time():
    """The reconciliation's skip activity skips every run it names, one request each, and returns each reply."""
    skip = FakeSkip()
    activities = table_reconciliation_activities_with_fakes(skip=skip)

    result = activities.skip_maintenance_runs({"run_ids": [RUN_1, RUN_9], "reason": "not started", "now": NOW})

    assert skip.requests == [
        SkipTableMaintenanceRunUseCaseInput(run_id=RUN_1, reason="not started", now=NOW_DT),
        SkipTableMaintenanceRunUseCaseInput(run_id=RUN_9, reason="not started", now=NOW_DT),
    ]
    assert result == {
        "runs": [
            {"run_id": RUN_1, "status": "skipped", "skipped": True},
            {"run_id": RUN_9, "status": "skipped", "skipped": True},
        ]
    }


def test_skip_runs_activity_refuses_an_unknown_run_without_retry():
    """A skip of a run that does not exist fails the reconciliation's skip activity at once, as not found."""
    activities = table_reconciliation_activities_with_fakes(skip=FakeSkip(error=NotFoundError("no run")))

    with pytest.raises(ApplicationError) as caught:
        activities.skip_maintenance_runs({"run_ids": [RUN_1], "reason": "not started", "now": NOW})

    assert caught.value.non_retryable
    assert caught.value.type == "NotFoundError"


def test_record_result_passes_fields():
    """The record result activity passes the run, attempt, outcome and metrics to the use case."""
    record = FakeRecordResult()
    activities = table_maintenance_activities_with_fakes(record_result=record)
    result = activities.record_table_maintenance_operation_result(
        {
            **PLANNED_RECORD_FIELDS,
            "run_id": RUN_1,
            "operation": "expire_snapshots",
            "attempt": 3,
            "succeeded": False,
            "metrics": {},
            "error": "spark job failed",
            "now": NOW,
        }
    )
    request = record.requests[0]
    assert (request.run_id, request.operation, request.attempt) == (
        RUN_1,
        "expire_snapshots",
        3,
    )
    assert request.succeeded is False
    assert request.metrics == {}
    assert request.error == "spark job failed"
    assert request.now == NOW_DT
    assert result == {"run_id": RUN_1, "status": "running", "failure_class": None, "next_step": None, "next_size": None}


def test_record_activity_passes_ending_and_attempt_limit():
    """The record activity passes what ended the attempt, whether its job may still run and the attempt limit."""
    record = FakeRecordResult()
    activities = table_maintenance_activities_with_fakes(record_result=record)
    activities.record_table_maintenance_operation_result(
        {
            **PLANNED_RECORD_FIELDS,
            "run_id": RUN_1,
            "operation": "rewrite_data_files",
            "attempt": 2,
            "succeeded": False,
            "metrics": {},
            "error": "spark job timed out",
            "now": NOW,
            "ended_by": "timed_out",
            "still_running": True,
            "max_attempts": 5,
        }
    )
    request = record.requests[0]
    assert (request.ended_by, request.still_running, request.max_attempts) == ("timed_out", True, 5)


def test_record_activity_passes_the_planned_policy():
    """The record activity passes the policy the run was planned under."""
    record = FakeRecordResult()
    activities = table_maintenance_activities_with_fakes(record_result=record)
    target = {"type": "namespace", "path": ["iceberg", "sales"]}
    activities.record_table_maintenance_operation_result(
        {
            **PLANNED_RECORD_FIELDS,
            "run_id": RUN_1,
            "operation": "rewrite_data_files",
            "attempt": 1,
            "succeeded": False,
            "metrics": {},
            "error": "boom",
            "now": NOW,
            "policy_id": NIGHTLY_POLICY_ID,
            "policy_version": 4,
            "policy_target": target,
        }
    )
    request = record.requests[0]
    assert (request.policy_id, request.policy_version, request.policy_target) == (NIGHTLY_POLICY_ID, 4, target)


def test_sync_input_is_built_from_the_payload_the_discovery_workflow_sends():
    """The sync input reads the discovery workflow's payload as sent, a namespace or none."""
    assert SyncDiscoveredTablesUseCaseInput.from_primitives(
        {"catalog": "iceberg", "namespace": "sales"}
    ) == SyncDiscoveredTablesUseCaseInput(catalog="iceberg", namespace="sales")
    assert SyncDiscoveredTablesUseCaseInput.from_primitives(
        {"catalog": "iceberg", "namespace": None}
    ) == SyncDiscoveredTablesUseCaseInput(catalog="iceberg")


def test_sync_activity_hands_the_use_case_the_input_built_from_the_payload():
    """The sync activity builds the use case input from the workflow payload with from_primitives."""
    sync = FakeSync()
    activities = TableDiscoveryActivities(sync=sync)

    activities.sync_discovered_tables({"catalog": "iceberg", "namespace": None})

    assert sync.requests == [
        SyncDiscoveredTablesUseCaseInput.from_primitives({"catalog": "iceberg", "namespace": None})
    ]


def test_sync_passes_catalog_and_namespace():
    """The sync activity passes the catalog and namespace and returns the sync counts."""
    sync = FakeSync()
    activities = TableDiscoveryActivities(sync=sync)
    result = activities.sync_discovered_tables({"catalog": "iceberg", "namespace": "s"})
    assert sync.requests[0].catalog == "iceberg"
    assert sync.requests[0].namespace == "s"
    assert result == {
        "registered": 1,
        "renamed": 2,
        "dropped": 3,
        "skipped": 4,
        "ensured": 0,
        "managed": 0,
        "unmanaged": 0,
        "failure": None,
    }
    activities.sync_discovered_tables({"catalog": "iceberg"})
    assert sync.requests[1].namespace is None


def test_record_maintenance_attempt_running_activity_passes_the_driver_start():
    """The record running activity builds its input from the payload and returns the recorded running time."""
    activities, fakes = _maintain()

    result = activities.record_maintenance_attempt_running(
        {
            "run_id": RUN_1,
            "operation": "rewrite_data_files",
            "attempt": 2,
            "started_running_at": "2026-10-24T01:00:00+00:00",
            "now": NOW,
        }
    )

    request = fakes["record_running"].requests[0]
    assert (request.run_id, request.operation, request.attempt) == (RUN_1, "rewrite_data_files", 2)
    assert request.started_running_at == datetime(2026, 10, 24, 1, 0, 0, tzinfo=UTC)
    assert request.now == NOW_DT
    assert result == {"status": "running", "started_running_at": "2026-10-24T01:00:00+00:00"}


def test_raise_table_maintenance_run_priority_activity_passes_the_priority():
    """The raise priority activity builds its input from the payload and returns the run's priority."""
    activities, fakes = _maintain()

    result = activities.raise_table_maintenance_run_priority({"run_id": RUN_1, "priority": "P1", "now": NOW})

    request = fakes["raise_priority"].requests[0]
    assert (request.run_id, request.priority, request.now) == (RUN_1, "P1", NOW_DT)
    assert result == {"priority": "P1", "raised": True}


def test_raise_table_maintenance_run_priority_activity_passes_no_priority():
    """A payload without a priority asks for the table's current priority."""
    activities, fakes = _maintain()

    activities.raise_table_maintenance_run_priority({"run_id": RUN_1, "priority": None, "now": NOW})

    assert fakes["raise_priority"].requests[0].priority is None


def test_skip_activity_passes_the_run_reason_and_time_and_returns_the_reply():
    """The skip activity builds its input from the payload and returns whether the run was skipped."""
    skip = FakeSkip()
    activities = table_maintenance_activities_with_fakes(skip=skip)

    result = activities.skip_table_maintenance_run({"run_id": RUN_1, "reason": "stopped", "now": NOW})

    assert skip.requests == [SkipTableMaintenanceRunUseCaseInput(run_id=RUN_1, reason="stopped", now=NOW_DT)]
    assert result == {"run_id": RUN_1, "status": "skipped", "skipped": True}


def test_skip_activity_returns_a_run_left_alone_as_not_skipped():
    """A run no longer pending comes back with its status and ``skipped`` false, and the activity does not fail."""
    reply = SkipTableMaintenanceRunUseCaseOutput(run_id=RUN_1, status="succeeded", skipped=False)
    activities = table_maintenance_activities_with_fakes(skip=FakeSkip(reply))

    result = activities.skip_table_maintenance_run({"run_id": RUN_1, "reason": "stopped", "now": NOW})

    assert result == {"run_id": RUN_1, "status": "succeeded", "skipped": False}


def test_skip_activity_refuses_an_unknown_run_without_retry():
    """A skip of a run that does not exist fails the activity at once, as not found."""
    activities = table_maintenance_activities_with_fakes(skip=FakeSkip(error=NotFoundError("no run")))

    with pytest.raises(ApplicationError) as caught:
        activities.skip_table_maintenance_run({"run_id": RUN_1, "reason": "stopped", "now": NOW})

    assert caught.value.non_retryable
    assert caught.value.type == "NotFoundError"


def test_cancel_activity_passes_the_run_and_time_and_returns_the_reply():
    """The cancel activity builds its input from the payload and returns whether the run was cancelled."""
    cancel = FakeCancel()
    activities = table_maintenance_activities_with_fakes(cancel=cancel)

    result = activities.cancel_table_maintenance_run({"run_id": RUN_1, "now": NOW})

    assert cancel.requests == [CancelTableMaintenanceRunUseCaseInput(run_id=RUN_1, now=NOW_DT)]
    assert result == {"run_id": RUN_1, "status": "cancelled", "cancelled": True}


def test_cancel_activity_returns_a_run_left_alone_as_not_cancelled():
    """A run in flight or ended comes back with its status and ``cancelled`` false, and the activity does not fail."""
    reply = CancelTableMaintenanceRunUseCaseOutput(run_id=RUN_1, status="succeeded", cancelled=False)
    activities = table_maintenance_activities_with_fakes(cancel=FakeCancel(reply))

    result = activities.cancel_table_maintenance_run({"run_id": RUN_1, "now": NOW})

    assert result == {"run_id": RUN_1, "status": "succeeded", "cancelled": False}


def test_cancel_activity_refuses_an_unknown_run_without_retry():
    """A cancel of a run that does not exist fails the activity at once, as not found."""
    activities = table_maintenance_activities_with_fakes(cancel=FakeCancel(error=NotFoundError("no run")))

    with pytest.raises(ApplicationError) as caught:
        activities.cancel_table_maintenance_run({"run_id": RUN_1, "now": NOW})

    assert caught.value.non_retryable
    assert caught.value.type == "NotFoundError"


def test_issue_reconciliation_id_returns_the_issued_id():
    """The activity returns the id the use case issued, as a primitive dict."""
    activities = table_reconciliation_activities_with_fakes()

    issued = activities.issue_reconciliation_id({})

    assert issued["reconciliation_id"].startswith("rc-")
    assert set(issued) == {"reconciliation_id"}


def test_issue_run_ids_returns_one_id_per_requested_run():
    """The activity returns as many run ids as the request counts, as a list in a primitive dict."""
    activities = table_reconciliation_activities_with_fakes()

    issued = activities.issue_run_ids({"count": 3})

    assert len(issued["run_ids"]) == 3
    assert all(run_id.startswith("mr-") for run_id in issued["run_ids"])
