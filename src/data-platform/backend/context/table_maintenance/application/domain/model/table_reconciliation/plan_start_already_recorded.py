"""Define the PlanStartAlreadyRecorded exception."""

from __future__ import annotations


class PlanStartAlreadyRecorded(ValueError):
    """Raise when a reconciliation's plan start is recorded after another one was, or with nothing to start."""
