"""Define the RunOperationMismatch exception."""

from __future__ import annotations


class RunOperationMismatch(ValueError):
    """Raise when a request about a maintenance run names an operation other than the run's own."""
