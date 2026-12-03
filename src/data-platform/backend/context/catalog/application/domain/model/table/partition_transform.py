"""Define the PartitionTransform value object."""

from __future__ import annotations

import re

from pydantic import model_validator

from base import InvariantViolation, ValueObject
from context.catalog.application.domain.model.table.partition_transform_kind import PartitionTransformKind

_NUMBERED = frozenset({PartitionTransformKind.BUCKET, PartitionTransformKind.TRUNCATE})
_WRITTEN = re.compile(r"^(?:(identity|year|month|day|hour|void)|(bucket|truncate)\[([1-9]\d*)\])$")


class PartitionTransform(ValueObject):
    """How a partition field derives its value from its source column.

    ``argument`` is the bucket count of ``bucket`` and the width of ``truncate``, at least 1, and
    None for every other kind. A transform this backend does not know is ``unknown`` and keeps the
    text it was read from in ``raw``, so nothing is lost; ``raw`` is None for every known kind.
    """

    kind: PartitionTransformKind
    argument: int | None = None
    raw: str | None = None

    @model_validator(mode="after")
    def _argument_and_raw_fit_the_kind(self) -> PartitionTransform:
        if self.kind in _NUMBERED:
            if self.argument is None or self.argument < 1:
                raise ValueError(f"a {self.kind} transform needs a number of at least 1, not {self.argument}")
        elif self.argument is not None:
            raise ValueError(f"a {self.kind} transform takes no number")
        if self.kind is PartitionTransformKind.UNKNOWN:
            if not self.raw:
                raise ValueError("an unknown transform keeps the text it was read from")
        elif self.raw is not None:
            raise ValueError(f"a {self.kind} transform keeps no text of its own")
        return self

    @classmethod
    def parse(cls, text: str) -> PartitionTransform:
        """Read a transform a user wrote in Iceberg's text form, or raise InvariantViolation.

        The forms are ``identity``, ``year``, ``month``, ``day``, ``hour``, ``void``, ``bucket[N]``
        and ``truncate[W]``, with N and W at least 1: the form ``text()`` writes back. A transform
        read from the catalog is not parsed here, since an unknown one is kept, not refused.
        """
        matched = _WRITTEN.match(text)
        if matched is None:
            raise InvariantViolation(
                f"partition transform {text!r} is not one of identity, year, month, day, hour, "
                "void, bucket[N] or truncate[W]"
            )
        plain, numbered, argument = matched.groups()
        if plain is not None:
            return cls(kind=PartitionTransformKind(plain))
        return cls(kind=PartitionTransformKind(numbered), argument=int(argument))

    def text(self) -> str:
        """Return Iceberg's text form: ``day``, ``bucket[16]``, ``truncate[4]``, or an unknown transform's own text."""
        if self.kind is PartitionTransformKind.UNKNOWN:
            return str(self.raw)
        if self.kind in _NUMBERED:
            return f"{self.kind}[{self.argument}]"
        return str(self.kind)
