"""Define the assess_maintenance domain service."""

from __future__ import annotations

from typing import TYPE_CHECKING

from context.table_maintenance.application.domain.model.shared import (
    AssessmentReason,
    DriftedPartition,
    MaintenanceAssessment,
    MaintenanceOperation,
    Measurement,
    MeasurementComparison,
    MeasurementUnit,
    OperationAssessment,
    PlannedOperation,
    SizeSource,
    TableObservation,
)
from context.table_maintenance.application.domain.model.table import (
    DEFAULT_OPERATION_COOLDOWNS,
    DEFAULT_PARTITION_SELECTION_SETTINGS,
)
from context.table_maintenance.application.domain.model.table_maintenance_policy import (
    CompactionUnit,
    ExpireSnapshotsSpec,
    MaintenancePolicyContent,
    RewriteDataFilesSpec,
    RewriteManifestsSpec,
)
from context.table_maintenance.application.domain.service.shared import (
    TARGET_FILE_SIZE_PROPERTY,
    positive_int_property,
    resolve_snapshot_retention,
    resolve_target_file_size,
)
from context.table_maintenance.application.domain.service.table.any_condition_holds import (
    any_condition_holds,
)
from context.table_maintenance.application.domain.service.table.compute_reducible_files import (
    compute_reducible_files,
)
from context.table_maintenance.application.domain.service.table.select_compaction_partitions import (
    select_compaction_partitions,
)
from context.table_maintenance.application.domain.service.table.track_drifted_partitions import (
    track_drifted_partitions,
)

if TYPE_CHECKING:
    from datetime import datetime

    from context.table_maintenance.application.domain.model.table import (
        MaintenanceState,
        OperationCooldowns,
        PartitionSelectionSettings,
    )

DEFAULT_SMALL_MANIFEST_BYTES = 8 * 1024 * 1024
MANIFEST_TARGET_SIZE_PROPERTY = "commit.manifest.target-size-bytes"


def assess_maintenance(
    state: MaintenanceState,
    policy: MaintenancePolicyContent,
    observation: TableObservation,
    now: datetime,
    *,
    previous_drifted: tuple[DriftedPartition, ...],
    cooldowns: OperationCooldowns = DEFAULT_OPERATION_COOLDOWNS,
    partition_selection: PartitionSelectionSettings = DEFAULT_PARTITION_SELECTION_SETTINGS,
) -> MaintenanceAssessment:
    """Make one maintenance run assessment per operation of a table's maintenance state against a policy.

    The table's status is not read: whether to skip it is the caller's decision. ``previous_drifted``
    are the drifted partitions the last reconciliation recorded, whose ``since`` the tracking keeps.

    An operation whose block the policy leaves out is ``not_in_policy``. Compaction, manifest
    rewriting and snapshot expiry are ``drifted`` when the table is off their desired state: more
    reducible files or small manifests than ``at_most``, or any snapshot outside the retention, and
    ``at_desired_state`` otherwise. Orphan file removal has nothing the platform can measure, so its
    block alone makes it due, ``run_cooldown_elapsed``, and the platform interval holds it back. An
    operation marked as needing attention is ``needs_manual_intervention`` (with the mark's reason),
    whatever its cooldown; a mark set under an earlier applicable policy is lifted by the caller, not
    ignored here. A cooldown holds back only an operation that would otherwise run or wait for writes: one
    still inside the platform's cooldown (``cooldowns``) since its last run is ``in_run_cooldown``, or
    ``in_failure_backoff`` when its last runs failed, while one at its desired state stays
    ``at_desired_state``. The backoff doubles the cooldown per consecutive failure up to
    ``cooldowns.failure_backoff_cap``. Every
    operation in the policy carries its last run and failed runs in a row as evidence.

    A compaction per partition takes only the drifted partitions that ``partition_selection``
    allows: those drifted for the longest wait first (oldest first), then the most reducible files
    first, at most ``partitions_per_job``, leaving out those still being written (see
    ``select_compaction_partitions``). When every drifted partition is still being written, the
    compaction is ``waiting_for_writes``, with the latest write among them. The assessment also
    returns the drifted partitions with since when, whatever the compaction's reason, so the caller
    can record them.
    """
    assessed = [
        _assess(op, state, policy, observation, now, previous_drifted, cooldowns, partition_selection)
        for op in MaintenanceOperation.ordered()
    ]
    return MaintenanceAssessment(
        operations=tuple(assessment for assessment, _ in assessed),
        # Only the compaction tracks partitions, so at most one operation returns a non-empty tuple.
        drifted_partitions=next((tracked for _, tracked in assessed if tracked), ()),
    )


def _assess(
    op: MaintenanceOperation,
    table_state: MaintenanceState,
    policy: MaintenancePolicyContent,
    observation: TableObservation,
    now: datetime,
    previous_drifted: tuple[DriftedPartition, ...],
    cooldowns: OperationCooldowns,
    partition_selection: PartitionSelectionSettings,
) -> tuple[OperationAssessment, tuple[DriftedPartition, ...]]:
    """Return the assessment of one operation and the drifted partitions it tracked.

    The tracked partitions leave ``_measure`` beside the assessment, so the needs-manual-intervention
    and cooldown overrides below cannot drop them. Only a waiting compaction keeps ``last_written_at``.
    """
    if policy.spec_for(op) is None:
        return OperationAssessment(operation=op, reason=AssessmentReason.NOT_IN_POLICY), ()
    measured, planned, tracked = _measure(op, policy, observation, now, previous_drifted, partition_selection)
    state = table_state.operation_state(op)
    measured = measured.with_changes(last_run_at=state.last_attempt_at, consecutive_failures=state.consecutive_failures)
    waiting = measured.reason == AssessmentReason.WAITING_FOR_WRITES
    if op == MaintenanceOperation.REMOVE_ORPHAN_FILES:
        assessment = measured.with_changes(
            reason=AssessmentReason.RUN_COOLDOWN_ELAPSED, planned=PlannedOperation(operation=op)
        )
    elif not waiting and any_condition_holds(measured.measurements):
        assessment = measured.with_changes(
            reason=AssessmentReason.DRIFTED,
            planned=PlannedOperation(operation=op) if planned is None else planned,
        )
    else:
        assessment = measured
    if state.attention is not None:
        return (
            assessment.with_changes(
                reason=AssessmentReason.NEEDS_MANUAL_INTERVENTION,
                intervention_reason=state.attention.reason,
                next_eligible_at=None,
                last_written_at=None,
                planned=None,
            ),
            tracked,
        )
    if state.last_attempt_at is None or assessment.reason == AssessmentReason.AT_DESIRED_STATE:
        return assessment, tracked
    next_eligible_at = state.last_attempt_at + state.effective_cooldown(
        cooldowns.for_operation(op), cooldowns.failure_backoff_cap
    )
    if now >= next_eligible_at:
        return assessment, tracked
    held = AssessmentReason.IN_FAILURE_BACKOFF if state.consecutive_failures > 0 else AssessmentReason.IN_RUN_COOLDOWN
    return (
        assessment.with_changes(reason=held, next_eligible_at=next_eligible_at, last_written_at=None, planned=None),
        tracked,
    )


def _measure(
    op: MaintenanceOperation,
    policy: MaintenancePolicyContent,
    observation: TableObservation,
    now: datetime,
    previous_drifted: tuple[DriftedPartition, ...],
    partition_selection: PartitionSelectionSettings,
) -> tuple[OperationAssessment, PlannedOperation | None, tuple[DriftedPartition, ...]]:
    """Return the not-due assessment with its measurements, the operation to plan if due, and the tracked partitions.

    A planned operation of None means the whole table. Only a compaction per partition tracks partitions.
    """
    match op:
        case MaintenanceOperation.REWRITE_DATA_FILES if policy.rewrite_data_files is not None:
            return _measure_compaction(
                policy.rewrite_data_files, observation, previous_drifted, now, partition_selection
            )
        case MaintenanceOperation.REWRITE_MANIFESTS if policy.rewrite_manifests is not None:
            return _measure_manifests(policy.rewrite_manifests, observation), None, ()
        case MaintenanceOperation.EXPIRE_SNAPSHOTS if policy.expire_snapshots is not None:
            return _measure_snapshots(policy.expire_snapshots, observation, now), None, ()
        case MaintenanceOperation.REMOVE_ORPHAN_FILES:
            # Nothing the platform can measure: nothing to compare, the block alone makes it due.
            return OperationAssessment(operation=op, reason=AssessmentReason.AT_DESIRED_STATE), None, ()
        case _:
            # The policy leaves the operation out: nothing to measure. ``_assess`` reports it
            # not in policy before measuring, so this keeps the same reason.
            return OperationAssessment(operation=op, reason=AssessmentReason.NOT_IN_POLICY), None, ()


def _over(key: str, observed: int, at_most: int) -> Measurement:
    """Return a count compared with its target: met (due) when it is over ``at_most``."""
    return Measurement(
        key=key,
        observed=observed,
        unit=MeasurementUnit.COUNT,
        threshold=at_most,
        comparison=MeasurementComparison.MORE_THAN,
    )


def _measure_compaction(
    spec: RewriteDataFilesSpec,
    observation: TableObservation,
    previous_drifted: tuple[DriftedPartition, ...],
    now: datetime,
    partition_selection: PartitionSelectionSettings,
) -> tuple[OperationAssessment, PlannedOperation | None, tuple[DriftedPartition, ...]]:
    """Measure the reducible files against the target, per partition or across the table.

    Per partition, each partition is compared on its own; the reducible files are the sum over the
    drifted partitions, which are the qualifying partitions. The job takes the selection of those
    partitions; if all of them wait for writes to settle, the reason is ``waiting_for_writes`` until
    the earliest of them may run, with the latest write among them.
    """
    op = MaintenanceOperation.REWRITE_DATA_FILES
    at_most = spec.target.reducible_files.at_most
    target = resolve_target_file_size(observation.properties)
    source = (
        SizeSource.TABLE_PROPERTY
        if positive_int_property(observation.properties, TARGET_FILE_SIZE_PROPERTY)
        else SizeSource.DEFAULT
    )
    reducible = [(p, compute_reducible_files(p, target)) for p in observation.partitions]
    base = OperationAssessment(
        operation=op,
        reason=AssessmentReason.AT_DESIRED_STATE,
        threshold=at_most,
        size_bytes=target,
        size_source=source,
    )
    target_size = Measurement(key="target_file_size", observed=target, unit=MeasurementUnit.BYTES)
    if spec.target.per == CompactionUnit.TABLE:
        total = sum(r for _, r in reducible)
        measured = base.with_changes(
            measured=total, measurements=(_over("reducible_files", total, at_most), target_size)
        )
        return measured, None, ()
    qualifying = [(p, r) for p, r in reducible if r > at_most]
    total = sum(r for _, r in qualifying)
    tracked = track_drifted_partitions(previous_drifted, [p for p, _ in qualifying], now)
    selection = select_compaction_partitions(qualifying, tracked, now, partition_selection)
    measured = base.with_changes(
        measured=total,
        qualifying_partitions=len(qualifying),
        measurements=(
            _over("reducible_files", total, at_most),
            target_size,
            Measurement(key="qualifying_partitions", observed=len(qualifying), unit=MeasurementUnit.COUNT),
            Measurement(key="selected_partitions", observed=len(selection.selected), unit=MeasurementUnit.COUNT),
            Measurement(key="waiting_partitions", observed=len(selection.waiting), unit=MeasurementUnit.COUNT),
        ),
    )
    if selection.all_waiting:
        waiting = measured.with_changes(
            reason=AssessmentReason.WAITING_FOR_WRITES,
            next_eligible_at=selection.waiting_until,
            last_written_at=max(
                (p.last_written_at for p in selection.waiting if p.last_written_at is not None), default=None
            ),
        )
        return waiting, None, tracked
    partitioned = {s.spec_id for s in observation.specs if not s.is_unpartitioned}
    if not selection.selected or any(p.spec_id not in partitioned for p in selection.selected):
        return measured, None, tracked
    return measured, PlannedOperation(operation=op, partitions=selection.selected), tracked


def _measure_manifests(spec: RewriteManifestsSpec, observation: TableObservation) -> OperationAssessment:
    """Count the manifests under the table's manifest target size, else under 8 MiB, against the target."""
    at_most = spec.target.small_manifests.at_most
    prop = positive_int_property(observation.properties, MANIFEST_TARGET_SIZE_PROPERTY)
    if prop is not None:
        threshold, source = prop, SizeSource.TABLE_PROPERTY
    else:
        threshold, source = DEFAULT_SMALL_MANIFEST_BYTES, SizeSource.DEFAULT
    small = sum(1 for m in observation.manifests if m.length_bytes < threshold)
    return OperationAssessment(
        operation=MaintenanceOperation.REWRITE_MANIFESTS,
        reason=AssessmentReason.AT_DESIRED_STATE,
        measured=small,
        threshold=at_most,
        size_bytes=threshold,
        size_source=source,
        measurements=(_over("small_manifests", small, at_most),),
    )


def _measure_snapshots(spec: ExpireSnapshotsSpec, observation: TableObservation, now: datetime) -> OperationAssessment:
    """Count the snapshots outside the resolved retention, the same retention the procedure is run with."""
    retention = resolve_snapshot_retention(spec.target, observation.properties)
    newest_first = sorted(observation.snapshots, key=lambda s: s.committed_at, reverse=True)
    cutoff = now - retention.max_snapshot_age
    expirable = sum(
        1
        for s in newest_first[retention.min_snapshots_to_keep :]
        if s.committed_at < cutoff and s.snapshot_id != observation.current_snapshot_id
    )
    return OperationAssessment(
        operation=MaintenanceOperation.EXPIRE_SNAPSHOTS,
        reason=AssessmentReason.AT_DESIRED_STATE,
        measured=expirable,
        threshold=0,
        measurements=(_over("expirable_snapshots", expirable, 0),),
    )
