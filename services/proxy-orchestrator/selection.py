"""Pure node selection and cooldown policy.

This module deliberately has no I/O and no database imports so the policy can be
unit-tested and reasoned about in isolation.
"""

from __future__ import annotations

import math
import random
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

BLOCKED_BASE_S = 1800
BLOCKED_CAP_S = 21600
RATE_LIMITED_S = 600
TRANSPORT_ERROR_S = 120

OUTCOMES = (
    "success",
    "blocked",
    "rate_limited",
    "transport_error",
    "empty",
)

_REPORT_OUTCOMES = frozenset(OUTCOMES)

#: Reasons returned when no node can be selected.
REASON_NO_NODES = "no_nodes"
REASON_NO_HEALTHY_NODES = "no_healthy_nodes"
REASON_ALL_COOLING = "all_nodes_cooling"
REASON_NO_CAPACITY = "no_capacity"


@dataclass(frozen=True, slots=True)
class NodeView:
    """A point-in-time view of one node used for a selection decision."""

    node_id: str
    proxy_url: str
    weight: float
    max_slots: int
    tags: frozenset[str]
    last_heartbeat: float
    proxy_ok: bool
    disabled: bool
    active_slots: int
    wg_ip: str = ""


@dataclass(frozen=True, slots=True)
class CooldownView:
    node_id: str
    scope: str  # "all" | "retailer"
    retailer: str
    country: str
    until: float


@dataclass(frozen=True, slots=True)
class CooldownDecision:
    """What a report should do to the cooldown table."""

    scope: str | None = None
    duration_s: int = 0
    streak: int = 0
    clear_retailer: bool = False
    clear_affinity: bool = False


@dataclass(frozen=True, slots=True)
class Selection:
    node: NodeView | None
    reason: str | None = None
    retry_after_s: int | None = None
    excluded: dict[str, str] = field(default_factory=dict)


def blocked_duration_s(streak: int) -> int:
    """Exponential backoff: 30m, 1h, 2h, 4h, capped at 6h.

    ``streak`` is the number of consecutive blocked reports, starting at 1.
    """

    exponent = max(0, int(streak) - 1)
    # Avoid a huge integer if a caller passes a nonsensical streak.
    exponent = min(exponent, 16)
    return min(BLOCKED_BASE_S * (2**exponent), BLOCKED_CAP_S)


def cooldown_decision(outcome: str, current_streak: int = 0) -> CooldownDecision:
    """Map a report outcome to the cooldown action it implies."""

    if outcome == "success":
        # Success clears the retailer cooldown and therefore resets the streak:
        # deleting the row is what resets it.
        return CooldownDecision(
            scope=None,
            duration_s=0,
            streak=0,
            clear_retailer=True,
            clear_affinity=False,
        )
    if outcome == "blocked":
        streak = max(0, int(current_streak)) + 1
        return CooldownDecision(
            scope="retailer",
            duration_s=blocked_duration_s(streak),
            streak=streak,
            clear_affinity=True,
        )
    if outcome == "rate_limited":
        # Fixed duration; it does not escalate the blocked backoff streak.
        streak = max(0, int(current_streak))
        return CooldownDecision(
            scope="retailer",
            duration_s=RATE_LIMITED_S,
            streak=streak,
            clear_affinity=True,
        )
    if outcome == "transport_error":
        return CooldownDecision(
            scope="all",
            duration_s=TRANSPORT_ERROR_S,
            streak=0,
            clear_affinity=False,
        )
    if outcome == "empty":
        return CooldownDecision(scope=None, duration_s=0, streak=current_streak)
    raise ValueError(f"unknown outcome: {outcome!r}")


def cooldown_active(cooldown: CooldownView, now: float) -> bool:
    return cooldown.until > now


def cooldown_matches(
    cooldown: CooldownView,
    retailer: str,
    country: str,
    now: float,
) -> bool:
    """Return True when ``cooldown`` blocks ``(retailer, country)``."""

    if not cooldown_active(cooldown, now):
        return False
    if cooldown.scope == "all":
        return True
    if cooldown.scope == "retailer":
        if cooldown.retailer != retailer:
            return False
        return not cooldown.country or cooldown.country == country
    return False


def node_is_stale(node: NodeView, now: float, timeout_s: float) -> bool:
    return (now - node.last_heartbeat) > timeout_s


def node_cooling(
    node_id: str,
    retailer: str,
    country: str,
    cooldowns: Iterable[CooldownView],
    now: float,
) -> list[CooldownView]:
    return [
        cd
        for cd in cooldowns
        if cd.node_id == node_id and cooldown_matches(cd, retailer, country, now)
    ]


def weighted_score(node: NodeView, slots: int) -> float:
    """Lower is better; weight amplifies a node's capacity."""

    weight = node.weight if node.weight > 0 else 1e-9
    return (node.active_slots + slots) / weight


def select_node(
    nodes: Sequence[NodeView],
    cooldowns: Sequence[CooldownView],
    *,
    retailer: str,
    country: str,
    slots: int = 1,
    required_tags: Iterable[str] = (),
    affinity_node_id: str | None = None,
    now: float,
    heartbeat_timeout_s: float,
    rng: random.Random | None = None,
    default_retry_after_s: int = 30,
) -> Selection:
    """Pick a node, honoring affinity first and weighted least-load second."""

    required = frozenset(required_tags)
    excluded: dict[str, str] = {}
    healthy: list[NodeView] = []

    for node in nodes:
        if node.disabled:
            excluded[node.node_id] = "disabled"
            continue
        if node_is_stale(node, now, heartbeat_timeout_s):
            excluded[node.node_id] = "stale"
            continue
        if not node.proxy_ok:
            excluded[node.node_id] = "unhealthy"
            continue
        if not required.issubset(node.tags):
            excluded[node.node_id] = "tags"
            continue
        healthy.append(node)

    eligible: list[NodeView] = []
    cooling_nodes: list[tuple[NodeView, list[CooldownView]]] = []

    for node in healthy:
        blocking = node_cooling(
            node.node_id, retailer, country, cooldowns, now
        )
        if blocking:
            excluded[node.node_id] = "cooling"
            cooling_nodes.append((node, blocking))
            continue
        if node.active_slots + slots > node.max_slots:
            excluded[node.node_id] = "capacity"
            continue
        eligible.append(node)

    if not nodes:
        return Selection(
            node=None,
            reason=REASON_NO_NODES,
            retry_after_s=default_retry_after_s,
            excluded=excluded,
        )

    if not eligible:
        if healthy and len(cooling_nodes) == len(healthy):
            blocked_until = [
                cd.until
                for _, cds in cooling_nodes
                for cd in cds
                if cd.until > now
            ]
            retry = default_retry_after_s
            if blocked_until:
                retry = max(1, math.ceil(min(blocked_until) - now))
            return Selection(
                node=None,
                reason=REASON_ALL_COOLING,
                retry_after_s=retry,
                excluded=excluded,
            )
        if healthy:
            return Selection(
                node=None,
                reason=REASON_NO_CAPACITY,
                retry_after_s=default_retry_after_s,
                excluded=excluded,
            )
        return Selection(
            node=None,
            reason=REASON_NO_HEALTHY_NODES,
            retry_after_s=default_retry_after_s,
            excluded=excluded,
        )

    if affinity_node_id is not None:
        for node in eligible:
            if node.node_id == affinity_node_id:
                return Selection(node=node, excluded=excluded)

    chooser = rng.choice if rng is not None else random.choice
    best_score = min(weighted_score(node, slots) for node in eligible)
    tied = sorted(
        (
            node
            for node in eligible
            if weighted_score(node, slots) <= best_score + 1e-9
        ),
        key=lambda node: node.node_id,
    )
    chosen = tied[0] if len(tied) == 1 else chooser(tied)
    return Selection(node=chosen, excluded=excluded)


def is_report_outcome(value: str) -> bool:
    return value in _REPORT_OUTCOMES
