"""Define the DiscoveryRules value object."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import field_validator

from base import ValueObject
from context.table_maintenance.application.domain.model.table_discovery_policy.rule.discovery_rule import DiscoveryRule
from context.table_maintenance.application.domain.model.table_discovery_policy.rule.rule_action import RuleAction
from context.table_maintenance.application.domain.model.table_discovery_policy.rule.table_name_pattern import (
    TableNamePattern,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_FIELDS = ("action", "table_name_pattern")


class DiscoveryRules(ValueObject):
    """The ordered rules of a discovery policy; the last rule that matches a table decides it.

    A policy needs at least one rule, and may hold exclude rules only. A table that no rule matches is
    not managed. Positions count from 1.
    """

    rules: tuple[DiscoveryRule, ...]

    @field_validator("rules")
    @classmethod
    def _at_least_one(cls, rules: tuple[DiscoveryRule, ...]) -> tuple[DiscoveryRule, ...]:
        if not rules:
            raise ValueError("a discovery policy needs at least one rule")
        return rules

    @classmethod
    def from_fields(cls, rows: Sequence[Mapping[str, str]]) -> DiscoveryRules:
        """Return the rules given as fields, in the order sent.

        Each row holds exactly ``action`` and ``table_name_pattern``. A missing or an unknown field raises a
        ValueError naming it and the rule's position (never a KeyError, which would read as not found); an
        unknown action, an empty pattern or no rule at all raises a ValueError too.
        """
        built: list[DiscoveryRule] = []
        for position, row in enumerate(rows, start=1):
            missing = [field for field in _FIELDS if field not in row]
            unknown = sorted(set(row) - set(_FIELDS))
            if missing or unknown:
                problems = [f"missing field {f}" for f in missing] + [f"unknown field {f}" for f in unknown]
                raise ValueError(f"rule {position}: {', '.join(problems)}")
            built.append(
                DiscoveryRule(
                    action=RuleAction(row["action"]),
                    table_name_pattern=TableNamePattern(value=row["table_name_pattern"]),
                )
            )
        return cls(rules=tuple(built))

    def has_include(self) -> bool:
        """Return whether any rule includes, so that some table could be managed by these rules."""
        return any(rule.action is RuleAction.INCLUDE for rule in self.rules)

    def deciding_position(self, table: str) -> int | None:
        """Return the 1-based position of the last rule that matches the table, or None when none does."""
        for position in range(len(self.rules), 0, -1):
            if self.rules[position - 1].matches(table):
                return position
        return None

    def manages(self, table: str) -> tuple[bool, int | None]:
        """Return whether the table is managed and the position of the rule that decided it.

        The table is managed when its last matching rule is an include; the position is None when no rule matches.
        """
        position = self.deciding_position(table)
        if position is None:
            return False, None
        return self.rules[position - 1].action is RuleAction.INCLUDE, position
