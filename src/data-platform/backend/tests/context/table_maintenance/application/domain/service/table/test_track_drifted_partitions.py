"""Test the track_drifted_partitions domain service."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest

from context.table_maintenance.application.domain.model.shared import DriftedPartition, PartitionStats
from context.table_maintenance.application.domain.service.table import track_drifted_partitions

NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)


def p(spec_id, *values, written=None, files=10):
    """Build the stats of one partition."""
    return PartitionStats(
        spec_id=spec_id,
        values=values,
        data_file_count=files,
        position_delete_file_count=0,
        equality_delete_file_count=0,
        total_data_file_size_bytes=0,
        last_written_at=written,
    )


def since(partition, at):
    """Build the drifted entry of a partition."""
    return DriftedPartition(spec_id=partition.spec_id, values=partition.values, since=at)


def test_a_newly_drifted_partition_is_tracked_since_now():
    """A partition seen drifted for the first time is tracked since now."""
    assert track_drifted_partitions((), [p(0, "eu")], NOW) == (DriftedPartition(spec_id=0, values=("eu",), since=NOW),)


def test_a_tracked_partition_keeps_its_since():
    """A partition already tracked keeps the time it was first seen."""
    eu = p(0, "eu")
    assert track_drifted_partitions((since(eu, NOW - timedelta(hours=2)),), [eu], NOW) == (
        since(eu, NOW - timedelta(hours=2)),
    )


def test_a_partition_back_at_its_desired_state_is_dropped():
    """A tracked partition no longer drifted is dropped."""
    assert track_drifted_partitions((since(p(0, "eu"), NOW),), [], NOW) == ()


def test_the_same_values_in_two_specs_are_two_entries():
    """The same values in two specs are two partitions, each with its own since."""
    old = since(p(0, "eu"), NOW - timedelta(hours=1))
    assert track_drifted_partitions((old,), [p(0, "eu"), p(1, "eu")], NOW) == (old, since(p(1, "eu"), NOW))


def test_the_result_does_not_depend_on_the_order_of_the_observation():
    """The same partitions in two orders give equal results, sorted by spec then values."""
    a, b, c = p(1, "a"), p(0, "b"), p(0, "a")
    forward = track_drifted_partitions((), [a, b, c], NOW)
    backward = track_drifted_partitions((), [c, b, a], NOW)
    assert forward == backward
    assert [(t.spec_id, t.values) for t in forward] == [(0, ("a",)), (0, ("b",)), (1, ("a",))]


def test_a_round_tripped_entry_still_matches():
    """An entry stored and loaded still matches the partition it was tracked from."""
    observed = p(0, 1, 1.5, True, None, "o'neil")
    entry = track_drifted_partitions((), [observed], NOW)[0]
    assert DriftedPartition.from_primitives(entry.to_primitives()).is_of(observed)


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_a_partition_with_a_non_finite_value_is_not_tracked(value):
    """A NaN or infinite value cannot be stored as JSON nor compared equal, so the partition is left out."""
    assert track_drifted_partitions((), [p(0, 1, value)], NOW) == ()


def test_a_non_finite_partition_does_not_stop_the_others_being_tracked():
    """The finite partitions beside a non-finite one are still tracked."""
    assert track_drifted_partitions((), [p(0, math.nan), p(0, 1.5)], NOW) == (
        DriftedPartition(spec_id=0, values=(1.5,), since=NOW),
    )
