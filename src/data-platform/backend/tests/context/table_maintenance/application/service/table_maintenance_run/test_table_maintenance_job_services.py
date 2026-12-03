"""Test the submit, job status and job delete services."""

from __future__ import annotations

import copy
import logging
from datetime import UTC, datetime
from typing import Any

import pytest

from context.table_maintenance.application.domain.model.shared import (
    ComputeSize,
    MaintenanceOperation,
    PartitionFieldInfo,
    PartitionSpecInfo,
    SpecPartitions,
    TableId,
    TableMaintenanceRunId,
    TablePriority,
)
from context.table_maintenance.application.domain.model.table import Table, TableName
from context.table_maintenance.application.domain.model.table_maintenance_run import (
    ExpireSnapshotsJobContent,
    NextAttempt,
    NextStep,
    RewriteDataFilesJobContent,
    RunStatusName,
    TableMaintenanceRun,
    TriggerType,
)
from context.table_maintenance.application.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from context.table_maintenance.application.port.inbound.table_maintenance_run import (
    DeleteMaintenanceJobUseCaseInput,
    ForwardTableMaintenanceResultUseCaseInput,
    GetMaintenanceJobStatusUseCaseInput,
    RecordTableMaintenanceOperationResultUseCaseInput,
    SubmitMaintenanceOperationUseCaseInput,
)
from context.table_maintenance.application.port.outbound.table_maintenance_run import (
    ExpireSnapshotsJob,
    JobPartitionField,
    JobPartitionSpec,
    RewriteDataFilesJob,
    SubmitMaintenanceJobGateway,
    SubmitMaintenanceJobGatewayInput,
    SubmitMaintenanceJobGatewayOutput,
    TableMaintenanceRunsRepo,
)
from context.table_maintenance.application.service.table_maintenance_run import (
    DeleteMaintenanceJobService,
    ForwardTableMaintenanceResultService,
    GetMaintenanceJobStatusService,
    RecordTableMaintenanceOperationResultService,
    SubmitMaintenanceOperationService,
)
from tests.context.table_maintenance.discovery_decision_samples import MANAGED
from tests.context.table_maintenance.fakes.in_memory_table_maintenance_runs_repo import (
    InMemoryTableMaintenanceRunsRepo,
)
from tests.context.table_maintenance.fakes.job_content import job_content
from tests.context.table_maintenance.fakes.scripted_read_maintenance_event_log_gateway import (
    ScriptedReadMaintenanceEventLogGateway,
)
from tests.context.table_maintenance.fakes.scripted_read_maintenance_job_evidence_gateway import (
    ScriptedReadMaintenanceJobEvidenceGateway,
)
from tests.context.table_maintenance.fakes.scripted_read_maintenance_job_processes_gateway import (
    ScriptedReadMaintenanceJobProcessesGateway,
)
from tests.context.table_maintenance.fakes.track_calls import track_calls
from tests.context.table_maintenance.planned_record_fields import PLANNED_RECORD_FIELDS

RUN_1 = "mr-00000000000000000000000001"
UNKNOWN_RUN = "mr-7zzzzzzzzzzzzzzzzzzzzzzzzz"

NAME = TableName(catalog="iceberg", namespace="sales", table="orders")
KEY = ("iceberg", "sales", "orders")
OPS = MaintenanceOperation
REGION = PartitionFieldInfo(
    field_id=1000, name="region", source_column="region", source_type="string", transform="identity"
)
DAY = PartitionFieldInfo(field_id=1001, name="ts_day", source_column="ts", source_type="timestamptz", transform="day")
BY_REGION = SpecPartitions(spec=PartitionSpecInfo(spec_id=0, fields=(REGION,)), values=(("eu",),))
BY_DAY = SpecPartitions(spec=PartitionSpecInfo(spec_id=1, fields=(DAY,)), values=((20412,), (None,)))


def _table(repo, now, settings=None, uuid="u-1", name=NAME):
    table = Table.register(TableId(uuid), name, MANAGED, now)
    repo.create(table)
    return table


def _stored_run(
    runs_repo, now, operation=OPS.REWRITE_DATA_FILES, trigger=TriggerType.SCHEDULED, content=None, **kwargs
) -> TableMaintenanceRun:
    created = TableMaintenanceRun.create(
        TableMaintenanceRunId(RUN_1),
        TableId("u-1"),
        trigger,
        operation,
        now,
        content=job_content(operation) if content is None else content,
        execution_ref="wf-run-1",
        **kwargs,
    )
    runs_repo.create(created)
    return created


@pytest.fixture
def run(runs_repo, tables_repo, now):
    """Provide a stored compaction run of two partition specs, with an option."""
    _table(tables_repo, now)
    return _stored_run(
        runs_repo,
        now,
        content=RewriteDataFilesJobContent.from_primitives(
            {
                "target_file_size_bytes": 536870912,
                "options": {"min_input_files": 2},
                "partitions": [BY_REGION.to_primitives(), BY_DAY.to_primitives()],
            }
        ),
    )


@pytest.fixture
def submitter(runs_repo, tables_repo, submit_job):
    """Provide the submit maintenance operation service on the fakes."""
    return SubmitMaintenanceOperationService(runs_repo, tables_repo, submit_job)


def _submit(submitter, now, **overrides):
    fields: dict[str, Any] = {
        "run_id": RUN_1,
        "operation": "rewrite_data_files",
        "attempt": 1,
        "result_report_base_url": "http://tm.example:8000/",
        "now": now,
        "size": "S",
    }
    fields.update(overrides)
    return submitter.execute(SubmitMaintenanceOperationUseCaseInput(**fields))


def test_submit_submits_job_then_records_attempt_with_its_job_name(submitter, run, submit_job, now):
    """Submitting sends the job to the gateway and records the attempt with its job name."""
    out = _submit(submitter, now)
    assert out.job_name == f"job-{RUN_1}-rewrite_data_files-1"
    job = submit_job.jobs[out.job_name]
    assert (job.run_id, job.operation, job.attempt) == (
        RUN_1,
        "rewrite_data_files",
        1,
    )
    assert (job.catalog, job.namespace, job.table) == ("iceberg", "sales", "orders")
    assert job.job == RewriteDataFilesJob(
        target_file_size_bytes=536870912,
        partitions=(
            JobPartitionSpec(spec_id=0, fields=(JobPartitionField("region", "string", "identity"),), values=(("eu",),)),
            JobPartitionSpec(
                spec_id=1, fields=(JobPartitionField("ts", "timestamptz", "day"),), values=((20412,), (None,))
            ),
        ),
        min_input_files=2,
    )
    assert len(run.attempts) == 1
    assert run.attempts[0].job_name == out.job_name


def test_submit_builds_the_run_result_callback_url(submitter, run, submit_job, now):
    """The job posts its result to the run's own result route, which names no operation."""
    out = _submit(submitter, now)
    assert submit_job.jobs[out.job_name].result_report_url == (
        f"http://tm.example:8000/v1/table-maintenance-runs/{RUN_1}/result"
    )


def test_submit_takes_the_job_from_the_runs_content(submitter, runs_repo, tables_repo, submit_job, now):
    """An expiry is submitted with the cutoff and the count its run was created with, not ones worked out again."""
    _table(tables_repo, now)
    cutoff = datetime(2026, 10, 23, tzinfo=UTC)
    _stored_run(
        runs_repo,
        now,
        operation=OPS.EXPIRE_SNAPSHOTS,
        content=ExpireSnapshotsJobContent.from_primitives(
            {"older_than": cutoff.isoformat(), "retain_last": 4, "options": {"stream_results": True}}
        ),
    )
    _submit(submitter, now, operation="expire_snapshots")
    (call,) = submit_job.calls
    assert call.job == ExpireSnapshotsJob(older_than=cutoff, retain_last=4, stream_results=True)


def test_submit_refuses_another_operation(submitter, runs_repo, tables_repo, submit_job, now):
    """A submit naming an operation the run does not run is a conflict and submits nothing."""
    _table(tables_repo, now)
    _stored_run(runs_repo, now, operation=OPS.EXPIRE_SNAPSHOTS)
    with pytest.raises(ConflictError, match=f"run {RUN_1} does not run rewrite_data_files"):
        _submit(submitter, now)
    assert submit_job.calls == []
    assert runs_repo.get(TableMaintenanceRunId(RUN_1)).attempts == ()


def test_submit_records_the_attempt_before_submitting_then_attaches_the_job(
    submitter, run, runs_repo, submit_job, log, now
):
    """The attempt is recorded before the job is submitted and the job name is attached after."""
    track_calls(runs_repo, "update", "runs.update", log, lambda r: r.id.value)
    track_calls(submit_job, "submit", "job.submit", log, lambda i: i.run_id)
    _submit(submitter, now)
    assert log == [
        ("runs.update", RUN_1),
        ("job.submit", RUN_1),
        ("runs.update", RUN_1),
    ]


def test_submit_never_calls_the_gateway_for_a_rejected_attempt(submitter, run, runs_repo, submit_job, now):
    """A rejected attempt never reaches the gateway."""
    with pytest.raises(ConflictError):
        _submit(submitter, now, attempt=3)
    with pytest.raises(ConflictError):
        _submit(submitter, now, operation="remove_orphan_files")
    assert submit_job.calls == []
    assert runs_repo.get(TableMaintenanceRunId(RUN_1)).attempts == ()


class _FailingSubmitGateway(SubmitMaintenanceJobGateway):
    def submit(self, input):  # noqa: A002
        raise RuntimeError("k8s down")


def test_failed_submit_can_be_recorded_and_the_next_attempt_goes_through(runs_repo, tables_repo, run, submit_job, now):
    """A failed submit can be recorded as failed and the next attempt is submitted."""
    failing = SubmitMaintenanceOperationService(runs_repo, tables_repo, _FailingSubmitGateway())
    with pytest.raises(RuntimeError, match="k8s down"):
        _submit(failing, now)
    recorder = RecordTableMaintenanceOperationResultService(
        runs_repo,
        tables_repo,
        ScriptedReadMaintenanceJobEvidenceGateway(),
        ScriptedReadMaintenanceEventLogGateway(),
        size_memory={},
    )
    recorder.execute(
        RecordTableMaintenanceOperationResultUseCaseInput(
            run_id=RUN_1,
            operation="rewrite_data_files",
            attempt=1,
            succeeded=False,
            metrics={},
            error="submit failed",
            now=now,
            **PLANNED_RECORD_FIELDS,
        )
    )
    stored = runs_repo.get(TableMaintenanceRunId(RUN_1))
    assert (stored.status.name, len(stored.attempts)) == (RunStatusName.RETRY_WAITING, 1)
    working = SubmitMaintenanceOperationService(runs_repo, tables_repo, submit_job)
    out = _submit(working, now, attempt=2)
    assert out.job_name == f"job-{RUN_1}-rewrite_data_files-2"


def test_a_compaction_without_partitions_submits_the_whole_table(submitter, runs_repo, tables_repo, submit_job, now):
    """A compaction whose content names no partition submits a job without partitions: the whole table."""
    _table(tables_repo, now)
    _stored_run(runs_repo, now)
    _submit(submitter, now)
    assert next(iter(submit_job.jobs.values())).job.partitions == ()


def test_retried_submit_leaves_one_job_and_records_the_attempt_once(submitter, run, submit_job, now):
    """A retried submit leaves one job and records the attempt once."""
    first = _submit(submitter, now)
    second = _submit(submitter, now)
    assert first == second
    assert len(submit_job.calls) == 2
    assert len(submit_job.jobs) == 1
    assert [(a.attempt, a.job_name) for a in run.attempts] == [(1, first.job_name)]


def test_retried_submit_after_a_lost_record_still_records_the_attempt(submitter, run, runs_repo, submit_job, now):
    """A retried submit still records the attempt when the first record was lost."""
    submit_job.submit(
        SubmitMaintenanceJobGatewayInput(
            run_id=RUN_1,
            operation="rewrite_data_files",
            attempt=1,
            catalog="iceberg",
            namespace="sales",
            table="orders",
            job=RewriteDataFilesJob(target_file_size_bytes=1),
            result_report_url="http://x",
        )
    )
    out = _submit(submitter, now)
    assert len(submit_job.jobs) == 1
    stored = runs_repo.get(TableMaintenanceRunId(RUN_1))
    assert [(a.attempt, a.job_name) for a in stored.attempts] == [(1, out.job_name)]


def test_submit_next_attempt_uses_a_new_job_name(submitter, run, submit_job, now):
    """The next attempt submits a job with a new name."""
    _submit(submitter, now)
    run.fail(1, "boom", now, next_attempt=NextAttempt(step=NextStep.RETRY_SAME, size=ComputeSize.S))
    out = _submit(submitter, now, attempt=2)
    assert out.job_name == f"job-{RUN_1}-rewrite_data_files-2"
    assert len(submit_job.jobs) == 2


def test_submit_rejects_bad_requests(submitter, run, submit_job, tables_repo, now):
    """Requests for an unknown run or an invalid operation are rejected and not submitted."""
    with pytest.raises(NotFoundError):
        _submit(submitter, now, run_id=UNKNOWN_RUN)
    with pytest.raises(ValidationError):
        _submit(submitter, now, operation="defragment")
    assert submit_job.calls == []
    del tables_repo.items["u-1"]
    with pytest.raises(NotFoundError):
        _submit(submitter, now)


# --- callback ---


def _callback(operation: str | None) -> ForwardTableMaintenanceResultUseCaseInput:
    return ForwardTableMaintenanceResultUseCaseInput(
        run_id=RUN_1, operation=operation, attempt=1, succeeded=True, metrics={}, error=None
    )


def test_callback_forwards_the_runs_operation_when_the_body_names_none(runs_repo, tables_repo, results, now):
    """A callback that names no operation is forwarded with the run's own."""
    _table(tables_repo, now)
    _stored_run(runs_repo, now, operation=OPS.EXPIRE_SNAPSHOTS)
    ForwardTableMaintenanceResultService(runs_repo, results).execute(_callback(None))
    (call,) = results.calls
    assert call.operation == "expire_snapshots"


def test_callback_refuses_another_operation(runs_repo, tables_repo, results, now):
    """A callback naming an operation the run does not run is invalid and sends nothing."""
    _table(tables_repo, now)
    _stored_run(runs_repo, now, operation=OPS.EXPIRE_SNAPSHOTS)
    with pytest.raises(ValidationError, match="the run's operation is expire_snapshots"):
        ForwardTableMaintenanceResultService(runs_repo, results).execute(_callback("rewrite_data_files"))
    assert results.calls == []


# --- job status / delete ---


def _status_input(run_id=RUN_1, operation="rewrite_data_files", attempt=1):
    return GetMaintenanceJobStatusUseCaseInput(run_id=run_id, operation=operation, attempt=attempt)


def test_get_job_status_passes_state_and_error_through(runs_repo, run, read_job):
    """The job status service passes the state and error of the gateway through."""
    read_job.set_state(RUN_1, "rewrite_data_files", 1, "FAILED", "OOM")
    service = GetMaintenanceJobStatusService(runs_repo, read_job, ScriptedReadMaintenanceJobProcessesGateway())
    out = service.execute(_status_input())
    assert (out.state, out.error) == ("FAILED", "OOM")
    missing = service.execute(_status_input(attempt=2))
    assert (missing.state, missing.error) == ("NOT_FOUND", None)
    assert [(c.run_id, c.operation, c.attempt) for c in read_job.calls] == [
        (RUN_1, "rewrite_data_files", 1),
        (RUN_1, "rewrite_data_files", 2),
    ]


def test_get_job_status_rejects_unknown_state(runs_repo, run, read_job):
    """A job state the service does not know raises a ValidationError."""
    read_job.set_state(RUN_1, "rewrite_data_files", 1, "WEIRD")
    with pytest.raises(ValidationError):
        GetMaintenanceJobStatusService(runs_repo, read_job, ScriptedReadMaintenanceJobProcessesGateway()).execute(
            _status_input()
        )


@pytest.mark.parametrize(("operation", "attempt"), [("nope", 1), ("rewrite_data_files", 0)])
def test_get_job_status_rejects_invalid_operation_or_attempt(runs_repo, run, read_job, operation, attempt):
    """An invalid operation or attempt is rejected before the gateway is called."""
    with pytest.raises(ValidationError):
        GetMaintenanceJobStatusService(runs_repo, read_job, ScriptedReadMaintenanceJobProcessesGateway()).execute(
            _status_input(operation=operation, attempt=attempt)
        )
    assert read_job.calls == []


def test_get_job_status_refuses_another_operation(runs_repo, run, read_job):
    """A status read naming an operation the run does not run is a conflict and reads nothing."""
    with pytest.raises(ConflictError, match=f"run {RUN_1} does not run expire_snapshots"):
        GetMaintenanceJobStatusService(runs_repo, read_job, ScriptedReadMaintenanceJobProcessesGateway()).execute(
            _status_input(operation="expire_snapshots")
        )
    assert read_job.calls == []


def test_get_job_status_of_an_unknown_run_is_not_found(runs_repo, read_job):
    """A status read for a run that does not exist raises NotFoundError and reads nothing."""
    with pytest.raises(NotFoundError):
        GetMaintenanceJobStatusService(runs_repo, read_job, ScriptedReadMaintenanceJobProcessesGateway()).execute(
            _status_input(run_id=UNKNOWN_RUN)
        )
    assert read_job.calls == []


def test_job_status_reports_the_driver_start(runs_repo, run, read_job):
    """A job that exists reports when its driver started, read from the pods."""
    pods = ScriptedReadMaintenanceJobProcessesGateway()
    started = datetime(2026, 11, 20, 3, 0, 5, tzinfo=UTC)
    read_job.set_state(RUN_1, "rewrite_data_files", 1, "RUNNING")
    pods.set_driver_started_at(RUN_1, "rewrite_data_files", 1, started.isoformat())

    out = GetMaintenanceJobStatusService(runs_repo, read_job, pods).execute(_status_input())

    assert (out.state, out.started_running_at) == ("RUNNING", started)
    assert [(c.run_id, c.operation, c.attempt) for c in pods.calls] == [(RUN_1, "rewrite_data_files", 1)]


def test_job_status_without_a_started_driver_has_no_driver_start(runs_repo, run, read_job):
    """A job whose driver has not started reports no driver start."""
    read_job.set_state(RUN_1, "rewrite_data_files", 1, "PENDING")

    out = GetMaintenanceJobStatusService(runs_repo, read_job, ScriptedReadMaintenanceJobProcessesGateway()).execute(
        _status_input()
    )

    assert (out.state, out.started_running_at) == ("PENDING", None)


def test_job_status_of_a_job_being_submitted_answers(runs_repo, run, read_job):
    """A job the cluster is still submitting answers ``SUBMITTING``, which the workflow does not replace."""
    read_job.set_state(RUN_1, "rewrite_data_files", 1, "SUBMITTING")

    out = GetMaintenanceJobStatusService(runs_repo, read_job, ScriptedReadMaintenanceJobProcessesGateway()).execute(
        _status_input()
    )

    assert (out.state, out.started_running_at) == ("SUBMITTING", None)


def test_job_status_of_a_missing_job_reads_no_pods(runs_repo, run, read_job):
    """A job that is gone reads no pods."""
    pods = ScriptedReadMaintenanceJobProcessesGateway()

    out = GetMaintenanceJobStatusService(runs_repo, read_job, pods).execute(_status_input())

    assert (out.state, out.started_running_at) == ("NOT_FOUND", None)
    assert pods.calls == []


def test_job_status_survives_a_failed_processes_read(runs_repo, run, read_job, caplog):
    """A pods read that fails keeps the state and leaves the driver start out, logged as an error with its traceback.

    Without the driver start the attempt stays queued, so the error must be visible.
    """
    pods = ScriptedReadMaintenanceJobProcessesGateway()
    pods.error = RuntimeError("k8s down")
    read_job.set_state(RUN_1, "rewrite_data_files", 1, "RUNNING")

    with caplog.at_level(logging.ERROR):
        out = GetMaintenanceJobStatusService(runs_repo, read_job, pods).execute(_status_input())

    assert (out.state, out.started_running_at) == ("RUNNING", None)
    [record] = [r for r in caplog.records if "cannot read the processes" in r.getMessage()]
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None
    assert record.exc_info[1] is pods.error


def test_job_status_survives_a_running_start_it_cannot_read(runs_repo, run, read_job, caplog):
    """A driver start the pods report in a form that is not a time is logged and left unknown; the state answers."""
    pods = ScriptedReadMaintenanceJobProcessesGateway()
    read_job.set_state(RUN_1, "rewrite_data_files", 1, "RUNNING")
    pods.set_driver_started_at(RUN_1, "rewrite_data_files", 1, "not-a-time")

    with caplog.at_level(logging.ERROR):
        out = GetMaintenanceJobStatusService(runs_repo, read_job, pods).execute(_status_input())

    assert (out.state, out.started_running_at) == ("RUNNING", None)
    assert [r for r in caplog.records if "cannot read the processes" in r.getMessage()]


def test_delete_job_forwards_the_attempt_to_the_gateway(runs_repo, run, delete_job):
    """Deleting a job forwards the run, operation and attempt to the gateway."""
    out = DeleteMaintenanceJobService(runs_repo, delete_job).execute(
        DeleteMaintenanceJobUseCaseInput(run_id=RUN_1, operation="rewrite_data_files", attempt=2)
    )
    assert (out.run_id, out.operation, out.attempt) == (
        RUN_1,
        "rewrite_data_files",
        2,
    )
    assert [(c.run_id, c.operation, c.attempt) for c in delete_job.calls] == [(RUN_1, "rewrite_data_files", 2)]


@pytest.mark.parametrize(("operation", "attempt"), [("nope", 1), ("rewrite_data_files", 0)])
def test_delete_job_rejects_invalid_operation_or_attempt(runs_repo, run, delete_job, operation, attempt):
    """An invalid operation or attempt is rejected before the gateway is called."""
    with pytest.raises(ValidationError):
        DeleteMaintenanceJobService(runs_repo, delete_job).execute(
            DeleteMaintenanceJobUseCaseInput(run_id=RUN_1, operation=operation, attempt=attempt)
        )
    assert delete_job.calls == []


def test_delete_job_refuses_another_operation(runs_repo, run, delete_job):
    """A delete naming an operation the run does not run is a conflict and deletes nothing."""
    with pytest.raises(ConflictError, match=f"run {RUN_1} does not run expire_snapshots"):
        DeleteMaintenanceJobService(runs_repo, delete_job).execute(
            DeleteMaintenanceJobUseCaseInput(run_id=RUN_1, operation="expire_snapshots", attempt=1)
        )
    assert delete_job.calls == []


def test_another_operation_is_exactly_a_conflict_error_with_the_run_and_operation(runs_repo, run, delete_job):
    """The refusal is a ConflictError itself (the web answers 409, Temporal names its type) with the exact text."""
    with pytest.raises(ConflictError, match=f"^run {RUN_1} does not run expire_snapshots$") as refused:
        DeleteMaintenanceJobService(runs_repo, delete_job).execute(
            DeleteMaintenanceJobUseCaseInput(run_id=RUN_1, operation="expire_snapshots", attempt=1)
        )
    assert refused.type is ConflictError


def test_delete_job_of_an_unknown_run_is_not_found(runs_repo, delete_job):
    """A delete for a run that does not exist raises NotFoundError and deletes nothing."""
    with pytest.raises(NotFoundError):
        DeleteMaintenanceJobService(runs_repo, delete_job).execute(
            DeleteMaintenanceJobUseCaseInput(run_id=UNKNOWN_RUN, operation="rewrite_data_files", attempt=1)
        )
    assert delete_job.calls == []


class _CopyingRunsRepo(TableMaintenanceRunsRepo):
    """Hand out and store copies, like a SQL repo that overwrites the row."""

    def __init__(self):
        self.inner = InMemoryTableMaintenanceRunsRepo()

    def create(self, entity):
        return self.inner.create(copy.deepcopy(entity))

    def create_all(self, runs):
        return self.inner.create_all([copy.deepcopy(r) for r in runs])

    def get(self, entity_id):
        stored = self.inner.get(entity_id)
        return None if stored is None else copy.deepcopy(stored)

    def list_all(self):
        return [copy.deepcopy(r) for r in self.inner.list_all()]

    def update(self, run):
        return self.inner.update(copy.deepcopy(run))

    def list_by_table(self, table_uuid, limit=50):
        return [copy.deepcopy(r) for r in self.inner.list_by_table(table_uuid, limit)]


class _CancelDuringSubmitGateway(SubmitMaintenanceJobGateway):
    """Record the attempt as failed while the submit is still running."""

    def __init__(self, recorder, now):
        self.recorder = recorder
        self.now = now

    def submit(self, input):  # noqa: A002
        self.recorder.execute(
            RecordTableMaintenanceOperationResultUseCaseInput(
                run_id=input.run_id,
                operation=input.operation,
                attempt=input.attempt,
                succeeded=False,
                metrics={},
                error="cancelled",
                now=self.now,
                **PLANNED_RECORD_FIELDS,
            )
        )
        return SubmitMaintenanceJobGatewayOutput(job_name="job-cancelled")


def test_submit_does_not_overwrite_a_run_cancelled_during_the_submit(tables_repo, now):
    """A run recorded as failed during the submit is not overwritten when the job name is attached."""
    runs_repo = _CopyingRunsRepo()
    _table(tables_repo, now)
    _stored_run(runs_repo, now)
    recorder = RecordTableMaintenanceOperationResultService(
        runs_repo,
        tables_repo,
        ScriptedReadMaintenanceJobEvidenceGateway(),
        ScriptedReadMaintenanceEventLogGateway(),
        size_memory={},
    )
    submitter = SubmitMaintenanceOperationService(
        runs_repo,
        tables_repo,
        _CancelDuringSubmitGateway(recorder, now),
    )
    out = _submit(submitter, now)
    assert out.job_name == "job-cancelled"
    stored = runs_repo.get(TableMaintenanceRunId(RUN_1))
    assert stored.status.name is RunStatusName.RETRY_WAITING
    assert [(a.attempt, a.job_name) for a in stored.attempts] == [(1, None)]


def test_submit_records_the_attempt_size(submitter, run, runs_repo, submit_job, now):
    """The attempt is recorded at its size and the job is submitted at it."""
    out = _submit(submitter, now, size="M")
    assert submit_job.jobs[out.job_name].size == "M"
    record = runs_repo.get(TableMaintenanceRunId(RUN_1)).attempt_record(1)
    assert record is not None
    assert record.size is ComputeSize.M


def test_submit_without_a_size_runs_at_s(submitter, run, submit_job, now):
    """A request without a size runs at S."""
    out = _submit(submitter, now)
    assert submit_job.jobs[out.job_name].size == "S"


def test_submit_refuses_an_unknown_size(submitter, run, runs_repo, submit_job, now):
    """A size outside S, M and L is refused before anything is recorded or submitted."""
    with pytest.raises(ValidationError, match="XL"):
        _submit(submitter, now, size="XL")
    assert submit_job.jobs == {}
    assert runs_repo.get(TableMaintenanceRunId(RUN_1)).attempts == ()


def test_submit_passes_the_runs_priority(submitter, runs_repo, tables_repo, submit_job, now):
    """The job is submitted with the priority the run was created with."""
    _table(tables_repo, now)
    _stored_run(runs_repo, now, trigger=TriggerType.MANUAL, priority=TablePriority.P1)
    out = _submit(submitter, now)
    assert submit_job.jobs[out.job_name].priority == "P1"


def test_submit_of_a_default_run_is_p3(submitter, run, submit_job, now):
    """A run created without a priority is submitted as P3."""
    out = _submit(submitter, now)
    assert submit_job.jobs[out.job_name].priority == "P3"
