from __future__ import annotations

import math
import random

from selection import (
    REASON_ALL_COOLING,
    REASON_NO_CAPACITY,
    REASON_NO_HEALTHY_NODES,
    REASON_NO_NODES,
    CooldownView,
    NodeView,
    cooldown_matches,
    select_node,
    weighted_score,
)

NOW = 1_000_000.0
TIMEOUT = 90.0


def make_node(node_id: str = "node-a", **overrides) -> NodeView:
    values = {
        "node_id": node_id,
        "proxy_url": f"socks5://10.10.0.{len(node_id)}:1080",
        "weight": 1.0,
        "max_slots": 10,
        "tags": frozenset({"uae"}),
        "last_heartbeat": NOW - 5,
        "proxy_ok": True,
        "disabled": False,
        "active_slots": 0,
        "wg_ip": "10.10.0.11",
    }
    values.update(overrides)
    return NodeView(**values)


def cooldown(
    node_id: str = "node-a",
    *,
    scope: str = "retailer",
    retailer: str = "carrefour",
    country: str = "UAE",
    until: float = NOW + 1800,
) -> CooldownView:
    return CooldownView(
        node_id=node_id,
        scope=scope,
        retailer=retailer,
        country=country,
        until=until,
    )


def pick(nodes, cooldowns=(), **overrides):
    kwargs = {
        "retailer": "carrefour",
        "country": "UAE",
        "slots": 1,
        "now": NOW,
        "heartbeat_timeout_s": TIMEOUT,
    }
    kwargs.update(overrides)
    return select_node(nodes, list(cooldowns), **kwargs)


def test_excludes_stale_node() -> None:
    node = make_node(last_heartbeat=NOW - TIMEOUT - 1)
    result = pick([node])
    assert result.node is None
    assert result.reason == REASON_NO_HEALTHY_NODES
    assert result.excluded[node.node_id] == "stale"


def test_excludes_disabled_and_unhealthy_nodes() -> None:
    disabled = make_node("disabled", disabled=True)
    unhealthy = make_node("unhealthy", proxy_ok=False)
    result = pick([disabled, unhealthy])
    assert result.node is None
    assert result.excluded["disabled"] == "disabled"
    assert result.excluded["unhealthy"] == "unhealthy"


def test_required_tags_must_all_match() -> None:
    node = make_node(tags=frozenset({"uae", "residential"}))
    assert pick([node], required_tags=["uae"]).node is not None
    result = pick([node], required_tags=["uae", "ksa"])
    assert result.node is None
    assert result.reason == REASON_NO_HEALTHY_NODES
    assert result.excluded[node.node_id] == "tags"


def test_capacity_is_respected() -> None:
    node = make_node(max_slots=5, active_slots=4)
    assert pick([node], slots=1).node is not None
    result = pick([node], slots=2)
    assert result.node is None
    assert result.reason == REASON_NO_CAPACITY
    assert result.excluded[node.node_id] == "capacity"


def test_retailer_country_cooldown_excludes_only_that_pair() -> None:
    node = make_node()
    cd = cooldown()
    result = pick([node], [cd])
    assert result.node is None
    assert result.reason == REASON_ALL_COOLING
    assert pick([node], [cd], retailer="swas").node is not None
    assert pick([node], [cd], country="KSA").node is not None


def test_country_agnostic_retailer_cooldown() -> None:
    node = make_node()
    cd = cooldown(country="")
    assert pick([node], [cd], country="UAE").node is None
    assert pick([node], [cd], country="KSA").node is None
    assert pick([node], [cd], retailer="swas").node is not None


def test_node_wide_cooldown_excludes_every_retailer() -> None:
    node = make_node()
    cd = cooldown(scope="all", retailer="", country="")
    assert pick([node], [cd], retailer="carrefour").node is None
    assert pick([node], [cd], retailer="swas").node is None


def test_expired_cooldown_does_not_exclude() -> None:
    node = make_node()
    cd = cooldown(until=NOW - 1)
    assert not cooldown_matches(cd, "carrefour", "UAE", NOW)
    assert pick([node], [cd]).node is not None


def test_weighted_least_load_prefers_heavier_node() -> None:
    light = make_node("light", weight=1.0)
    heavy = make_node("heavy", weight=3.0)
    result = pick([light, heavy], slots=1)
    assert result.node is not None
    assert result.node.node_id == "heavy"
    assert weighted_score(heavy, 1) < weighted_score(light, 1)


def test_load_can_outweigh_weight() -> None:
    heavy = make_node("heavy", weight=2.0, active_slots=8)
    light = make_node("light", weight=1.0, active_slots=0)
    result = pick([heavy, light], slots=1)
    assert result.node is not None
    assert result.node.node_id == "light"


def test_random_tie_break_uses_injected_rng() -> None:
    first = make_node("a")
    second = make_node("b")

    class FirstChoice:
        def choice(self, values):
            return values[0]

    class LastChoice:
        def choice(self, values):
            return values[-1]

    result_first = pick([first, second], rng=FirstChoice())
    result_last = pick([first, second], rng=LastChoice())
    assert result_first.node is not None
    assert result_last.node is not None
    assert result_first.node.node_id == "a"
    assert result_last.node.node_id == "b"


def test_tie_break_is_deterministic_for_a_seed() -> None:
    nodes = [make_node("a"), make_node("b"), make_node("c")]
    first = pick(nodes, rng=random.Random(7)).node
    second = pick(nodes, rng=random.Random(7)).node
    assert first is not None and second is not None
    assert first.node_id == second.node_id


def test_affinity_wins_when_pinned_node_is_eligible() -> None:
    pinned = make_node("pinned", weight=0.1, active_slots=5)
    other = make_node("other", weight=10.0)
    result = pick([pinned, other], affinity_node_id="pinned")
    assert result.node is not None
    assert result.node.node_id == "pinned"


def test_affinity_falls_back_when_pinned_node_is_ineligible() -> None:
    pinned = make_node("pinned", max_slots=1, active_slots=1)
    other = make_node("other")
    result = pick([pinned, other], affinity_node_id="pinned")
    assert result.node is not None
    assert result.node.node_id == "other"


def test_affinity_falls_back_when_pinned_node_is_cooling() -> None:
    pinned = make_node("pinned")
    other = make_node("other")
    result = pick(
        [pinned, other], [cooldown("pinned")], affinity_node_id="pinned"
    )
    assert result.node is not None
    assert result.node.node_id == "other"


def test_all_cooling_reports_retry_after() -> None:
    first = make_node("a")
    second = make_node("b")
    cooldowns = [
        cooldown("a", until=NOW + 120),
        cooldown("b", until=NOW + 300),
    ]
    result = pick([first, second], cooldowns)
    assert result.node is None
    assert result.reason == REASON_ALL_COOLING
    assert result.retry_after_s == math.ceil(120)


def test_no_nodes_reason() -> None:
    result = pick([])
    assert result.node is None
    assert result.reason == REASON_NO_NODES
    assert result.retry_after_s == 30


def test_one_healthy_node_with_capacity_still_wins_while_other_cools() -> None:
    cooling = make_node("cooling")
    healthy = make_node("healthy")
    result = pick([cooling, healthy], [cooldown("cooling")])
    assert result.node is not None
    assert result.node.node_id == "healthy"
