"""Test DiscoveryRules: the last matching rule decides."""

from __future__ import annotations

import pytest

from base import InvariantViolation
from context.table_maintenance.application.domain.model.table_discovery_policy import (
    DiscoveryRule,
    DiscoveryRules,
    RuleAction,
    TableNamePattern,
)


def _rules(*specs: tuple[RuleAction, str]) -> DiscoveryRules:
    return DiscoveryRules(
        rules=tuple(
            DiscoveryRule(action=action, table_name_pattern=TableNamePattern(value=pattern))
            for action, pattern in specs
        )
    )


INCLUDE = RuleAction.INCLUDE
EXCLUDE = RuleAction.EXCLUDE


@pytest.mark.parametrize(
    ("specs", "table", "expected"),
    [
        ([(INCLUDE, "*")], "orders", (True, 1)),
        ([(INCLUDE, "*"), (EXCLUDE, "*_tmp")], "refunds_tmp", (False, 2)),
        ([(INCLUDE, "*"), (EXCLUDE, "*_tmp")], "orders", (True, 1)),
        ([(INCLUDE, "*"), (EXCLUDE, "*_tmp"), (INCLUDE, "orders_tmp")], "orders_tmp", (True, 3)),
        ([(INCLUDE, "orders"), (INCLUDE, "customers")], "budget", (False, None)),
        ([(EXCLUDE, "*")], "x", (False, 1)),
    ],
)
def test_manages_by_the_last_matching_rule(
    specs: list[tuple[RuleAction, str]], table: str, expected: tuple[bool, int | None]
) -> None:
    """Manages by the last matching rule."""
    assert _rules(*specs).manages(table) == expected


def test_deciding_position_is_one_based_and_the_last_match() -> None:
    """Deciding position is one based and the last match."""
    rules = _rules((INCLUDE, "*"), (EXCLUDE, "*_tmp"), (INCLUDE, "orders_tmp"))

    assert rules.deciding_position("orders_tmp") == 3
    assert rules.deciding_position("refunds_tmp") == 2
    assert rules.deciding_position("orders") == 1


def test_deciding_position_is_none_when_nothing_matches() -> None:
    """Deciding position is none when nothing matches."""
    assert _rules((INCLUDE, "orders")).deciding_position("budget") is None


def test_no_rules_is_refused() -> None:
    """No rules is refused."""
    with pytest.raises(InvariantViolation, match="at least one rule"):
        DiscoveryRules(rules=())


@pytest.mark.parametrize(
    ("specs", "expected"),
    [
        ([(EXCLUDE, "*")], False),
        ([(EXCLUDE, "*_tmp"), (EXCLUDE, "*")], False),
        ([(INCLUDE, "*"), (EXCLUDE, "*_tmp")], True),
    ],
)
def test_has_include_tells_whether_any_rule_includes(specs: list[tuple[RuleAction, str]], expected: bool) -> None:
    """Rules with an include somewhere can include a table; exclude-only rules never can."""
    assert _rules(*specs).has_include() is expected


def test_from_fields_builds_rules_in_order() -> None:
    """Rules given as fields become the domain rules, in the order sent."""
    rules = DiscoveryRules.from_fields(
        ({"action": "include", "table_name_pattern": "*"}, {"action": "exclude", "table_name_pattern": "*_tmp"})
    )
    assert rules == _rules((INCLUDE, "*"), (EXCLUDE, "*_tmp"))


def test_from_fields_names_the_missing_field() -> None:
    """A rule missing a field is a ValueError naming the rule's position and the field, never a KeyError."""
    with pytest.raises(ValueError, match="^rule 2: missing field table_name_pattern$"):
        DiscoveryRules.from_fields(({"action": "include", "table_name_pattern": "*"}, {"action": "include"}))


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"action": "include", "table_name_pattern": "*", "outcome": "manage"}, "rule 1: unknown field outcome"),
        ({"action": "include", "pattern": "*"}, "rule 1: missing field table_name_pattern, unknown field pattern"),
        (
            {"table_name_pattern": "*", "b": "x", "a": "y"},
            "rule 1: missing field action, unknown field a, unknown field b",
        ),
    ],
)
def test_from_fields_refuses_an_unknown_field(fields: dict[str, str], message: str) -> None:
    """An unknown field is a ValueError naming it after any missing one, unknown fields sorted by name."""
    with pytest.raises(ValueError, match=f"^{message}$"):
        DiscoveryRules.from_fields((fields,))


def test_from_fields_refuses_no_rule_and_a_bad_action() -> None:
    """No rule at all is the domain's InvariantViolation; an unknown action is a ValueError."""
    with pytest.raises(InvariantViolation, match="at least one rule"):
        DiscoveryRules.from_fields(())
    with pytest.raises(ValueError, match="manage"):
        DiscoveryRules.from_fields(({"action": "manage", "table_name_pattern": "*"},))
