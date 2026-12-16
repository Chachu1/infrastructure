from __future__ import annotations

import pytest

from selection import (
    BLOCKED_BASE_S,
    BLOCKED_CAP_S,
    RATE_LIMITED_S,
    TRANSPORT_ERROR_S,
    CooldownView,
    blocked_duration_s,
    cooldown_decision,
    cooldown_matches,
)


def test_blocked_durations_are_exponential_and_capped() -> None:
    assert blocked_duration_s(1) == BLOCKED_BASE_S == 1800
    assert blocked_duration_s(2) == 3600
    assert blocked_duration_s(3) == 7200
    assert blocked_duration_s(4) == 14400
    assert blocked_duration_s(5) == BLOCKED_CAP_S == 21600
    assert blocked_duration_s(6) == BLOCKED_CAP_S
    assert blocked_duration_s(100) == BLOCKED_CAP_S


def test_blocked_decision_increments_streak_and_clears_affinity() -> None:
    decision = cooldown_decision("blocked", 0)
    assert decision.scope == "retailer"
    assert decision.duration_s == 1800
    assert decision.streak == 1
    assert decision.clear_affinity is True
    assert decision.clear_retailer is False

    next_decision = cooldown_decision("blocked", 1)
    assert next_decision.duration_s == 3600
    assert next_decision.streak == 2


def test_rate_limited_has_fixed_duration() -> None:
    decision = cooldown_decision("rate_limited", 4)
    assert decision.scope == "retailer"
    assert decision.duration_s == RATE_LIMITED_S == 600
    assert decision.streak == 4
    assert decision.clear_affinity is True


def test_transport_error_is_node_wide_and_short() -> None:
    decision = cooldown_decision("transport_error", 3)
    assert decision.scope == "all"
    assert decision.duration_s == TRANSPORT_ERROR_S == 120
    assert decision.streak == 0
    assert decision.clear_affinity is False


def test_empty_does_not_cool() -> None:
    decision = cooldown_decision("empty", 2)
    assert decision.scope is None
    assert decision.duration_s == 0
    assert decision.clear_retailer is False
    assert decision.clear_affinity is False


def test_success_clears_retailer_cooldown_and_resets_streak() -> None:
    decision = cooldown_decision("success", 5)
    assert decision.scope is None
    assert decision.clear_retailer is True
    assert decision.streak == 0
    assert decision.clear_affinity is False


def test_unknown_outcome_rejected() -> None:
    with pytest.raises(ValueError):
        cooldown_decision("teapot", 0)


def _cooldown(**overrides) -> CooldownView:
    values = {
        "node_id": "node-a",
        "scope": "retailer",
        "retailer": "carrefour",
        "country": "UAE",
        "until": 100.0,
    }
    values.update(overrides)
    return CooldownView(**values)


def test_cooldown_matching_semantics() -> None:
    assert cooldown_matches(_cooldown(), "carrefour", "UAE", 50.0)
    assert not cooldown_matches(_cooldown(), "carrefour", "KSA", 50.0)
    assert not cooldown_matches(_cooldown(), "swas", "UAE", 50.0)
    assert not cooldown_matches(_cooldown(), "carrefour", "UAE", 100.0)
    assert cooldown_matches(
        _cooldown(country=""), "carrefour", "KSA", 50.0
    )
    assert cooldown_matches(
        _cooldown(scope="all", retailer="", country=""),
        "anything",
        "ANY",
        50.0,
    )
