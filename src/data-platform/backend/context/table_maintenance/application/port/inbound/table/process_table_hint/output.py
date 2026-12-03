"""Define the ProcessTableHintUseCaseOutput."""

from __future__ import annotations

from typing import Literal

from base import UseCaseOutput


class ProcessTableHintUseCaseOutput(UseCaseOutput):
    """Carry the result of the request to react to a catalog event hint about one table or namespace."""

    action: Literal["discovery_requested", "notified", "renamed", "registered", "managed", "unmanaged", "ignored"]
