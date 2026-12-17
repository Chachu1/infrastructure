"""FastAPI control plane for the private proxy node fleet."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import secrets
import threading
import uuid
from collections.abc import Iterable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse

import models as m
from config import Settings
from db import (
    Store,
    iso_utc,
    parse_window_s,
    serialize_cooldown,
    serialize_event,
    serialize_lease,
    serialize_node,
    utcnow,
)
from probe import ProbeResult, socks5_probe
from selection import (
    OUTCOMES,
    CooldownView,
    NodeView,
    cooldown_decision,
    select_node,
)

logger = logging.getLogger("proxy_orchestrator")

CONSUMER_TOKEN_ENV = "PROXY_ORCHESTRATOR_TOKEN"
ADMIN_TOKEN_ENV = "PROXY_ORCHESTRATOR_ADMIN_TOKEN"
BUCKET_SECONDS = {"1h": 3600, "6h": 6 * 3600, "1d": 86400}


# --------------------------------------------------------------------- helpers
def client_ip(request: Request) -> str:
    """WireGuard source address of the caller.

    Exposed as a dependency so tests can override it to simulate ``10.10.0.N``.
    """

    return request.client.host if request.client is not None else ""


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _store(request: Request) -> Store:
    """Return the store, creating it on first request if lifespan was skipped.

    Production always goes through the lifespan, but constructing a store
    lazily keeps plain ``TestClient(app)`` usage working too.
    """

    app = request.app
    store = getattr(app.state, "store", None)
    if store is not None:
        return store
    with app.state.store_lock:
        store = getattr(app.state, "store", None)
        if store is None:
            store = Store(app.state.settings.db_path)
            app.state.store = store
    return store


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    token = token.strip()
    return token or None


def _check_token(request: Request, configured: str, env_name: str) -> None:
    if not configured:
        raise HTTPException(
            status_code=500,
            detail=f"{env_name} is not configured on the orchestrator",
        )
    provided = _bearer_token(request)
    if provided is None or not secrets.compare_digest(
        provided.encode("utf-8"), configured.encode("utf-8")
    ):
        raise HTTPException(
            status_code=401,
            detail="invalid or missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )


def require_consumer(request: Request) -> None:
    _check_token(
        request, _settings(request).consumer_token, CONSUMER_TOKEN_ENV
    )


def require_admin(request: Request) -> None:
    _check_token(request, _settings(request).admin_token, ADMIN_TOKEN_ENV)


def _node_subnet(settings: Settings) -> ipaddress.IPv4Network:
    try:
        network = ipaddress.ip_network(settings.node_subnet, strict=False)
    except ValueError as exc:  # pragma: no cover - configuration error
        raise RuntimeError(
            f"invalid PROXY_ORCHESTRATOR_NODE_SUBNET: {settings.node_subnet}"
        ) from exc
    if network.version != 4:
        raise RuntimeError("PROXY_ORCHESTRATOR_NODE_SUBNET must be IPv4")
    return network  # type: ignore[return-value]


def _validate_node_wg_ip(wg_ip: str, settings: Settings) -> ipaddress.IPv4Address:
    try:
        address = ipaddress.ip_address(wg_ip)
    except ValueError as exc:
        raise HTTPException(422, "wg_ip must be a valid IP address") from exc
    if address.version != 4:
        raise HTTPException(422, "wg_ip must be an IPv4 address")
    network = _node_subnet(settings)
    if address not in network:
        raise HTTPException(
            422, f"wg_ip must be inside {settings.node_subnet}"
        )
    if address == network.network_address or address == network.broadcast_address:
        raise HTTPException(422, "wg_ip must be a usable host address")
    if address == network.network_address + 1:
        raise HTTPException(422, "wg_ip must not be the WireGuard hub address")
    return address  # type: ignore[return-value]


def _require_node_source(
    source: str, expected_wg_ip: str, settings: Settings
) -> None:
    try:
        address = ipaddress.ip_address(source)
    except ValueError as exc:
        raise HTTPException(
            403, "node endpoints require a WireGuard source address"
        ) from exc
    if address.version != 4 or address not in _node_subnet(settings):
        raise HTTPException(
            403, "node endpoints are only reachable from the node subnet"
        )
    try:
        expected = ipaddress.ip_address(expected_wg_ip)
    except ValueError as exc:  # pragma: no cover - stored data is validated
        raise HTTPException(403, "node has an invalid registered address") from exc
    if address != expected:
        raise HTTPException(
            403, "source address does not match the registered WireGuard address"
        )


def _clamp_ttl(ttl_s: int | None, settings: Settings) -> int:
    value = settings.lease_ttl_default_s if ttl_s is None else int(ttl_s)
    return max(1, min(value, settings.lease_ttl_max_s))


def _actor(request: Request) -> str:
    return (request.headers.get("x-actor") or "dashboard-api").strip()[:128]


def _node_view(node: dict[str, Any], active_slots: int = 0) -> NodeView:
    return NodeView(
        node_id=node["node_id"],
        proxy_url=node["proxy_url"],
        weight=float(node["weight"]),
        max_slots=int(node["max_slots"]),
        tags=frozenset(node["tags"]),
        last_heartbeat=float(node["last_heartbeat"]),
        proxy_ok=bool(node["proxy_ok"]),
        disabled=bool(node["disabled"]),
        active_slots=active_slots,
        wg_ip=node["wg_ip"],
    )


def _cooldown_views(cooldowns: Iterable[dict[str, Any]]) -> list[CooldownView]:
    return [
        CooldownView(
            node_id=cd["node_id"],
            scope=cd["scope"],
            retailer=cd["retailer"],
            country=cd["country"],
            until=cd["until"],
        )
        for cd in cooldowns
    ]


def _group_cooldowns(
    cooldowns: Iterable[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for cooldown in cooldowns:
        grouped.setdefault(cooldown["node_id"], []).append(cooldown)
    return grouped


def _build_status(
    store: Store, settings: Settings, *, window_s: int, now: float
) -> dict[str, Any]:
    nodes = store.list_nodes()
    active_slots = store.active_slots_by_node(now)
    cooldowns = store.list_active_cooldowns(now)
    grouped = _group_cooldowns(cooldowns)
    leases = store.list_active_leases(now)

    node_payloads = [
        serialize_node(
            node,
            now=now,
            heartbeat_timeout_s=settings.heartbeat_timeout_s,
            active_slots=active_slots.get(node["node_id"], 0),
            cooldowns=grouped.get(node["node_id"], []),
        )
        for node in nodes
    ]

    since = now - window_s
    counts = {
        outcome: store.count_events(kind="report", outcome=outcome, since=since)
        for outcome in OUTCOMES
    }

    healthy = sum(1 for node in node_payloads if node["status"] in {"healthy", "cooling"})
    cooling = sum(1 for node in node_payloads if node["cooling"])
    stale = sum(1 for node in node_payloads if node["stale"])
    drained = sum(1 for node in node_payloads if node["disabled"])
    total_capacity = sum(
        int(node["max_slots"]) for node in node_payloads if not node["disabled"]
    )

    summary = {
        "nodes_total": len(node_payloads),
        "nodes_healthy": healthy,
        "nodes_cooling": cooling,
        "nodes_stale": stale,
        "nodes_drained": drained,
        "in_flight_slots": int(sum(active_slots.values())),
        "total_capacity": total_capacity,
        "active_leases": len(leases),
        "blocked": counts["blocked"],
        "rate_limited": counts["rate_limited"],
        "transport_error": counts["transport_error"],
        "success": counts["success"],
        "empty": counts["empty"],
        "total_reports": int(sum(counts.values())),
    }

    return {
        "generated_at": iso_utc(now),
        "window_s": window_s,
        "summary": summary,
        "nodes": node_payloads,
        "leases": [serialize_lease(lease, now=now) for lease in leases],
        "events": [
            serialize_event(event) for event in store.list_events(limit=20)
        ],
    }


async def _probe_node(
    store: Store,
    settings: Settings,
    node: dict[str, Any],
    *,
    now: float | None = None,
) -> ProbeResult:
    checked_at = utcnow() if now is None else now
    result = await socks5_probe(
        node["proxy_url"],
        canary_host=settings.probe_canary_host,
        canary_port=settings.probe_canary_port,
        timeout_s=settings.probe_timeout_s,
    )
    with store.lock:
        updated = store.update_probe(
            node["node_id"],
            now=checked_at,
            ok=result.ok,
            egress_ip=result.egress_ip,
            latency_ms=result.latency_ms,
        )
        if updated is not None:
            if result.ok:
                detail = f"egress={result.egress_ip} latency_ms={result.latency_ms}"
            else:
                detail = f"error={result.error}"
            store.add_event(
                "probe",
                ts=checked_at,
                node_id=node["node_id"],
                outcome="ok" if result.ok else "error",
                detail=detail,
            )
    logger.info(
        "probe node_id=%s ok=%s egress_ip=%s latency_ms=%s error=%s",
        node["node_id"],
        result.ok,
        result.egress_ip,
        result.latency_ms,
        result.error,
    )
    return result


async def _probe_all(app: FastAPI) -> None:
    store: Store = app.state.store
    settings: Settings = app.state.settings
    nodes = [node for node in store.list_nodes() if not node["disabled"]]
    if not nodes:
        return
    await asyncio.gather(
        *(_probe_node(store, settings, node) for node in nodes),
        return_exceptions=True,
    )


async def _lease_reaper(app: FastAPI) -> None:
    store: Store = app.state.store
    settings: Settings = app.state.settings
    interval = max(1.0, settings.lease_reaper_interval_s)
    while True:
        await asyncio.sleep(interval)
        try:
            removed = store.delete_expired_leases(utcnow())
            if removed:
                logger.debug("reaped %d expired leases", removed)
        except Exception:  # pragma: no cover - defensive
            logger.exception("lease reaper failed")


async def _event_pruner(app: FastAPI) -> None:
    store: Store = app.state.store
    settings: Settings = app.state.settings
    interval = max(1.0, settings.event_prune_interval_s)
    while True:
        await asyncio.sleep(interval)
        try:
            cutoff = utcnow() - settings.retention_days * 86400
            removed = store.prune_events(cutoff)
            if removed:
                logger.info("pruned %d expired events", removed)
        except Exception:  # pragma: no cover - defensive
            logger.exception("event pruner failed")


async def _probe_loop(app: FastAPI) -> None:
    settings: Settings = app.state.settings
    interval = max(1.0, settings.probe_interval_s)
    while True:
        try:
            await _probe_all(app)
        except Exception:  # pragma: no cover - defensive
            logger.exception("probe loop failed")
        await asyncio.sleep(interval)


# ------------------------------------------------------------------------- app
def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()

    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with app.state.store_lock:
            store = getattr(app.state, "store", None)
            if store is None:
                store = Store(settings.db_path)
                app.state.store = store
        now = utcnow()
        removed_leases = store.delete_expired_leases(now)
        pruned = store.prune_events(now - settings.retention_days * 86400)
        logger.info(
            "orchestrator started db=%s expired_leases=%d pruned_events=%d "
            "probe_enabled=%s",
            settings.db_path,
            removed_leases,
            pruned,
            settings.probe_enabled,
        )

        tasks = [
            asyncio.create_task(_lease_reaper(app), name="lease-reaper"),
            asyncio.create_task(_event_pruner(app), name="event-pruner"),
        ]
        if settings.probe_enabled:
            tasks.append(
                asyncio.create_task(_probe_loop(app), name="proxy-probe")
            )

        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            with app.state.store_lock:
                store = getattr(app.state, "store", None)
                app.state.store = None
                if store is not None:
                    store.close()
            logger.info("orchestrator stopped")

    app = FastAPI(
        title="Proxy Orchestrator",
        version="0.1.0",
        description="Private control plane for WireGuard proxy nodes.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.store = None
    app.state.store_lock = threading.Lock()

    # ------------------------------------------------------------- node APIs
    @app.post("/v1/nodes/register", response_model=m.RegisterResponse)
    def register_node(
        payload: m.RegisterRequest,
        request: Request,
        source: str = Depends(client_ip),
    ) -> m.RegisterResponse:
        settings = _settings(request)
        store = _store(request)
        expected = _validate_node_wg_ip(payload.wg_ip, settings)
        _require_node_source(source, str(expected), settings)

        now = utcnow()
        try:
            node = store.register_node(
                node_id=payload.node_id,
                wg_ip=str(expected),
                proxy_url=payload.proxy_url,
                max_slots=payload.max_slots,
                weight=payload.weight,
                tags=payload.tags,
                version=payload.version,
                now=now,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

        store.add_event(
            "register",
            ts=now,
            node_id=node["node_id"],
            detail=f"wg_ip={node['wg_ip']} version={node['version']}",
        )
        logger.info(
            "node registered node_id=%s wg_ip=%s max_slots=%s weight=%s",
            node["node_id"],
            node["wg_ip"],
            node["max_slots"],
            node["weight"],
        )
        return m.RegisterResponse(
            node_id=node["node_id"],
            heartbeat_interval_s=settings.heartbeat_interval_s,
        )

    @app.post(
        "/v1/nodes/{node_id}/heartbeat", response_model=m.HeartbeatResponse
    )
    def heartbeat(
        node_id: str,
        payload: m.HeartbeatRequest,
        request: Request,
        source: str = Depends(client_ip),
    ) -> m.HeartbeatResponse:
        settings = _settings(request)
        store = _store(request)
        node = store.get_node(node_id)
        if node is None:
            raise HTTPException(404, "node is not registered")
        _require_node_source(source, node["wg_ip"], settings)

        now = utcnow()
        stale_before = (
            now - float(node["last_heartbeat"]) > settings.heartbeat_timeout_s
        )
        updated = store.update_heartbeat(
            node_id,
            now=now,
            slots_in_use=payload.slots_in_use,
            cpu=payload.cpu,
            mem=payload.mem,
            uptime_s=payload.uptime_s,
            handshake_age_s=payload.tunnel_handshake_age_s,
            proxy_ok=payload.proxy_ok,
            egress_ip=payload.egress_ip,
            version=payload.version,
        )
        assert updated is not None

        changes: list[str] = []
        if stale_before:
            changes.append("recovered_from_stale")
        if payload.proxy_ok is not None and payload.proxy_ok != node["proxy_ok"]:
            changes.append(f"proxy_ok={payload.proxy_ok}")
        if (
            payload.egress_ip is not None
            and payload.egress_ip != node["egress_ip"]
        ):
            changes.append(f"egress_ip={payload.egress_ip}")
        if payload.version is not None and payload.version != node["version"]:
            changes.append(f"version={payload.version}")
        if changes:
            store.add_event(
                "heartbeat",
                ts=now,
                node_id=node_id,
                outcome="state_change",
                detail=", ".join(changes),
            )
            logger.info(
                "node heartbeat state change node_id=%s changes=%s",
                node_id,
                ",".join(changes),
            )

        return m.HeartbeatResponse(ok=True, server_time=iso_utc(now))

    # ----------------------------------------------------------- consumer APIs
    @app.post(
        "/v1/leases",
        response_model=m.LeaseResponse,
        status_code=201,
        dependencies=[Depends(require_consumer)],
    )
    def create_lease(payload: m.LeaseRequest, request: Request):
        settings = _settings(request)
        store = _store(request)
        now = utcnow()
        ttl_s = _clamp_ttl(payload.ttl_s, settings)

        with store.lock:
            nodes = store.list_nodes()
            active_slots = store.active_slots_by_node(now)
            cooldowns = _cooldown_views(store.list_active_cooldowns(now))
            affinity = (
                store.get_affinity(payload.affinity_key)
                if payload.affinity_key
                else None
            )
            views = [
                _node_view(node, active_slots.get(node["node_id"], 0))
                for node in nodes
            ]
            result = select_node(
                views,
                cooldowns,
                retailer=payload.retailer,
                country=payload.country,
                slots=payload.slots,
                required_tags=payload.required_tags,
                affinity_node_id=(
                    affinity["node_id"] if affinity is not None else None
                ),
                now=now,
                heartbeat_timeout_s=settings.heartbeat_timeout_s,
            )

            if result.node is None:
                retry_after = int(result.retry_after_s or 30)
                logger.info(
                    "lease denied retailer=%s country=%s reason=%s retry_after_s=%s",
                    payload.retailer,
                    payload.country,
                    result.reason,
                    retry_after,
                )
                return JSONResponse(
                    status_code=503,
                    content={
                        "reason": result.reason or "no_nodes",
                        "retry_after_s": retry_after,
                    },
                    headers={"Retry-After": str(retry_after)},
                )

            lease_id = uuid.uuid4().hex
            expires_at = now + ttl_s
            lease = store.create_lease(
                lease_id=lease_id,
                client_id=payload.client_id,
                retailer=payload.retailer,
                country=payload.country,
                task_id=payload.task_id,
                slots=payload.slots,
                node_id=result.node.node_id,
                affinity_key=payload.affinity_key,
                required_tags=payload.required_tags,
                created_at=now,
                expires_at=expires_at,
            )
            if payload.affinity_key:
                store.upsert_affinity(
                    payload.affinity_key,
                    result.node.node_id,
                    lease_id,
                    now,
                )
            store.add_event(
                "lease",
                ts=now,
                node_id=result.node.node_id,
                retailer=payload.retailer,
                country=payload.country,
                outcome="created",
                detail=(
                    f"client_id={payload.client_id} task_id={payload.task_id} "
                    f"slots={payload.slots} ttl_s={ttl_s}"
                ),
            )

        logger.info(
            "lease created lease_id=%s node_id=%s retailer=%s country=%s slots=%s",
            lease_id,
            result.node.node_id,
            payload.retailer,
            payload.country,
            payload.slots,
        )
        return m.LeaseResponse(
            lease_id=lease["lease_id"],
            node_id=lease["node_id"],
            proxy_url=result.node.proxy_url,
            expires_at=iso_utc(lease["expires_at"]),
        )

    @app.post(
        "/v1/leases/{lease_id}/report",
        response_model=m.ReportResponse,
        dependencies=[Depends(require_consumer)],
    )
    def report_lease(
        lease_id: str, payload: m.ReportRequest, request: Request
    ) -> m.ReportResponse:
        store = _store(request)
        now = utcnow()

        with store.lock:
            lease = store.get_lease(lease_id)
            if lease is None:
                raise HTTPException(404, "lease not found")

            node_id = lease["node_id"]
            existing = store.get_cooldown(
                node_id, "retailer", lease["retailer"], lease["country"]
            )
            decision = cooldown_decision(
                payload.outcome,
                existing["streak"] if existing is not None else 0,
            )
            cooldown_until: float | None = None

            if decision.clear_retailer:
                store.clear_retailer_cooldowns(
                    node_id, lease["retailer"], lease["country"]
                )
            elif decision.scope is not None:
                if decision.scope == "all":
                    retailer, country = "", ""
                    prior = store.get_cooldown(node_id, "all", "", "")
                else:
                    retailer, country = lease["retailer"], lease["country"]
                    prior = existing
                cooldown_until = max(
                    now + decision.duration_s,
                    float(prior["until"]) if prior is not None else 0.0,
                )
                store.upsert_cooldown(
                    node_id=node_id,
                    scope=decision.scope,
                    retailer=retailer,
                    country=country,
                    until=cooldown_until,
                    reason=(payload.detail or payload.outcome)[:500],
                    source="report",
                    streak=decision.streak,
                    now=now,
                )
                if decision.clear_affinity:
                    store.delete_affinity_for_lease(lease_id)

            store.add_event(
                "report",
                ts=now,
                node_id=node_id,
                retailer=lease["retailer"],
                country=lease["country"],
                outcome=payload.outcome,
                http_status=payload.http_status,
                detail=payload.detail,
            )

        logger.info(
            "lease report lease_id=%s node_id=%s retailer=%s country=%s outcome=%s http_status=%s",
            lease_id,
            node_id,
            lease["retailer"],
            lease["country"],
            payload.outcome,
            payload.http_status,
        )
        return m.ReportResponse(
            ok=True,
            cooldown_until=(
                iso_utc(cooldown_until) if cooldown_until is not None else None
            ),
        )

    @app.post(
        "/v1/leases/{lease_id}/extend",
        response_model=m.ExtendResponse,
        dependencies=[Depends(require_consumer)],
    )
    def extend_lease(
        lease_id: str, payload: m.ExtendRequest, request: Request
    ) -> m.ExtendResponse:
        settings = _settings(request)
        store = _store(request)
        now = utcnow()
        ttl_s = _clamp_ttl(payload.ttl_s, settings)

        with store.lock:
            lease = store.get_lease(lease_id)
            if lease is None:
                raise HTTPException(404, "lease not found")
            if lease["expires_at"] <= now:
                raise HTTPException(404, "lease has expired")
            expires_at = now + ttl_s
            updated = store.extend_lease(lease_id, expires_at=expires_at)
            assert updated is not None
            store.add_event(
                "lease",
                ts=now,
                node_id=lease["node_id"],
                retailer=lease["retailer"],
                country=lease["country"],
                outcome="extend",
                detail=f"ttl_s={ttl_s}",
            )
        return m.ExtendResponse(expires_at=iso_utc(expires_at))

    @app.post(
        "/v1/leases/{lease_id}/release",
        response_model=m.ReleaseResponse,
        dependencies=[Depends(require_consumer)],
    )
    def release_lease(
        lease_id: str, request: Request
    ) -> m.ReleaseResponse:
        store = _store(request)
        now = utcnow()
        with store.lock:
            lease = store.release_lease(lease_id)
            if lease is None:
                raise HTTPException(404, "lease not found")
            store.add_event(
                "lease",
                ts=now,
                node_id=lease["node_id"],
                retailer=lease["retailer"],
                country=lease["country"],
                outcome="release",
                detail=(
                    f"task_id={lease['task_id']} slots={lease['slots']} "
                    f"affinity_key={lease['affinity_key']}"
                ),
            )
        logger.info(
            "lease released lease_id=%s node_id=%s retailer=%s country=%s slots=%s",
            lease_id,
            lease["node_id"],
            lease["retailer"],
            lease["country"],
            lease["slots"],
        )
        return m.ReleaseResponse(ok=True, released=True)

    # -------------------------------------------------------------- admin APIs
    @app.get("/v1/admin/status", dependencies=[Depends(require_admin)])
    def admin_status(
        request: Request, window: str = Query(default="7d")
    ) -> dict[str, Any]:
        try:
            window_s = parse_window_s(window)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        payload = _build_status(
            _store(request), _settings(request), window_s=window_s, now=utcnow()
        )
        payload["window"] = window
        return payload

    @app.get("/v1/admin/events", dependencies=[Depends(require_admin)])
    def admin_events(
        request: Request,
        limit: int = Query(default=50, ge=1, le=500),
        before: int | None = Query(default=None, ge=1),
    ) -> dict[str, Any]:
        events = _store(request).list_events(limit=limit, before=before)
        next_before = (
            events[-1]["id"] if len(events) == limit and events else None
        )
        return {
            "events": [serialize_event(event) for event in events],
            "next_before": next_before,
        }

    @app.get("/v1/admin/timeseries", dependencies=[Depends(require_admin)])
    def admin_timeseries(
        request: Request,
        hours: int = Query(default=168, ge=1, le=24 * 90),
        bucket: str = Query(default="6h"),
    ) -> dict[str, Any]:
        bucket_s = BUCKET_SECONDS.get(bucket)
        if bucket_s is None:
            raise HTTPException(422, "bucket must be one of 1h, 6h, 1d")
        buckets = _store(request).timeseries(
            hours=hours, bucket_s=bucket_s, now=utcnow()
        )
        return {"hours": hours, "bucket": bucket, "buckets": buckets}

    @app.post(
        "/v1/admin/nodes/{node_id}/drain",
        dependencies=[Depends(require_admin)],
    )
    def admin_drain(
        node_id: str, payload: m.DrainRequest, request: Request
    ) -> dict[str, Any]:
        store = _store(request)
        settings = _settings(request)
        now = utcnow()
        node = store.get_node(node_id)
        if node is None:
            raise HTTPException(404, "node not found")
        reason = payload.reason if payload.disabled else None
        updated = store.set_node_disabled(
            node_id, disabled=payload.disabled, reason=reason
        )
        assert updated is not None
        store.add_event(
            "admin",
            ts=now,
            node_id=node_id,
            outcome="drain" if payload.disabled else "undrain",
            detail=reason,
            actor=_actor(request),
        )
        logger.info(
            "admin drain node_id=%s disabled=%s actor=%s",
            node_id,
            payload.disabled,
            _actor(request),
        )
        payload_node = serialize_node(
            updated,
            now=now,
            heartbeat_timeout_s=settings.heartbeat_timeout_s,
            active_slots=store.active_slots_by_node(now).get(node_id, 0),
            cooldowns=[
                cd
                for cd in store.list_active_cooldowns(now)
                if cd["node_id"] == node_id
            ],
        )
        return {"ok": True, "node": payload_node}

    @app.post(
        "/v1/admin/nodes/{node_id}/cooldown",
        dependencies=[Depends(require_admin)],
    )
    def admin_cooldown(
        node_id: str, payload: m.CooldownRequest, request: Request
    ) -> dict[str, Any]:
        store = _store(request)
        now = utcnow()
        if store.get_node(node_id) is None:
            raise HTTPException(404, "node not found")
        if payload.scope == "all":
            retailer, country = "", ""
        else:
            retailer = (payload.retailer or "").strip()
            country = (payload.country or "").strip()
        until = now + payload.duration_s
        cooldown = store.upsert_cooldown(
            node_id=node_id,
            scope=payload.scope,
            retailer=retailer,
            country=country,
            until=until,
            reason=(payload.reason or "manual")[:500],
            source="manual",
            streak=0,
            now=now,
        )
        store.add_event(
            "admin",
            ts=now,
            node_id=node_id,
            retailer=retailer or None,
            country=country or None,
            outcome="cooldown",
            detail=(
                f"scope={payload.scope} duration_s={payload.duration_s} "
                f"reason={payload.reason or 'manual'}"
            ),
            actor=_actor(request),
        )
        return {
            "ok": True,
            "cooldown": serialize_cooldown(cooldown, now=now),
        }

    @app.post(
        "/v1/admin/nodes/{node_id}/cooldown/clear",
        dependencies=[Depends(require_admin)],
    )
    def admin_clear_cooldown(
        node_id: str, payload: m.CooldownClearRequest, request: Request
    ) -> dict[str, Any]:
        store = _store(request)
        now = utcnow()
        if store.get_node(node_id) is None:
            raise HTTPException(404, "node not found")
        cleared = store.clear_cooldowns(
            node_id,
            scope=payload.scope,
            retailer=payload.retailer,
            country=payload.country,
        )
        store.add_event(
            "admin",
            ts=now,
            node_id=node_id,
            retailer=payload.retailer,
            country=payload.country,
            outcome="cooldown_clear",
            detail=(
                f"scope={payload.scope} cleared={cleared} "
                f"retailer={payload.retailer or '*'}"
            ),
            actor=_actor(request),
        )
        return {"ok": True, "cleared": cleared}

    @app.patch(
        "/v1/admin/nodes/{node_id}", dependencies=[Depends(require_admin)]
    )
    def admin_patch_node(
        node_id: str, payload: m.NodePatchRequest, request: Request
    ) -> dict[str, Any]:
        store = _store(request)
        settings = _settings(request)
        now = utcnow()
        if store.get_node(node_id) is None:
            raise HTTPException(404, "node not found")
        updated = store.patch_node(
            node_id,
            weight=payload.weight,
            max_slots=payload.max_slots,
            tags=payload.tags,
        )
        assert updated is not None
        changes = []
        if payload.weight is not None:
            changes.append(f"weight={payload.weight}")
        if payload.max_slots is not None:
            changes.append(f"max_slots={payload.max_slots}")
        if payload.tags is not None:
            changes.append(f"tags={','.join(payload.tags)}")
        store.add_event(
            "admin",
            ts=now,
            node_id=node_id,
            outcome="patch",
            detail=" ".join(changes),
            actor=_actor(request),
        )
        return {
            "ok": True,
            "node": serialize_node(
                updated,
                now=now,
                heartbeat_timeout_s=settings.heartbeat_timeout_s,
                active_slots=store.active_slots_by_node(now).get(node_id, 0),
                cooldowns=[
                    cd
                    for cd in store.list_active_cooldowns(now)
                    if cd["node_id"] == node_id
                ],
            ),
        }

    @app.post(
        "/v1/admin/nodes/{node_id}/probe",
        dependencies=[Depends(require_admin)],
    )
    async def admin_probe(node_id: str, request: Request) -> dict[str, Any]:
        store = _store(request)
        settings = _settings(request)
        node = store.get_node(node_id)
        if node is None:
            raise HTTPException(404, "node not found")
        checked_at = utcnow()
        result = await _probe_node(store, settings, node, now=checked_at)
        updated = store.get_node(node_id)
        return {
            "ok": result.ok,
            "node_id": node_id,
            "egress_ip": result.egress_ip,
            "latency_ms": result.latency_ms,
            "error": result.error,
            "checked_at": iso_utc(checked_at),
            "proxy_ok": updated["proxy_ok"] if updated else False,
        }

    @app.delete(
        "/v1/admin/nodes/{node_id}", dependencies=[Depends(require_admin)]
    )
    def admin_delete_node(node_id: str, request: Request) -> dict[str, Any]:
        store = _store(request)
        now = utcnow()
        if not store.delete_node(node_id):
            raise HTTPException(404, "node not found")
        store.add_event(
            "admin",
            ts=now,
            node_id=node_id,
            outcome="remove",
            detail="registry entry removed; WireGuard is unchanged",
            actor=_actor(request),
        )
        logger.info("admin removed node node_id=%s", node_id)
        return {"ok": True, "node_id": node_id}

    # --------------------------------------------------------- monitoring APIs
    @app.get("/status", dependencies=[Depends(require_admin)])
    def status(request: Request) -> dict[str, Any]:
        return _build_status(
            _store(request),
            _settings(request),
            window_s=7 * 86400,
            now=utcnow(),
        )

    @app.get(
        "/metrics",
        response_class=PlainTextResponse,
        dependencies=[Depends(require_admin)],
    )
    def metrics(request: Request) -> PlainTextResponse:
        return PlainTextResponse(
            _metrics_text(
                _store(request), _settings(request), now=utcnow()
            ),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    @app.get("/health")
    def health(request: Request) -> dict[str, Any]:
        try:
            _store(request).ping()
        except Exception as exc:  # pragma: no cover - defensive
            raise HTTPException(503, "database unavailable") from exc
        return {"status": "ok", "time": iso_utc(utcnow())}

    @app.get("/ready")
    def ready(request: Request) -> JSONResponse:
        """Aggregate readiness for private monitors; no node details, no auth.

        Cooldowns and capacity are deliberately ignored: they are scoped or
        transient and do not mean the fleet is down.
        """

        store = _store(request)
        try:
            store.ping()
        except Exception as exc:  # pragma: no cover - defensive
            raise HTTPException(503, "database unavailable") from exc
        settings = _settings(request)
        now = utcnow()
        healthy = _healthy_node_count(
            store.list_nodes(),
            now=now,
            heartbeat_timeout_s=settings.heartbeat_timeout_s,
        )
        return JSONResponse(
            status_code=200 if healthy > 0 else 503,
            content={
                "status": "ready" if healthy > 0 else "not_ready",
                "healthy_nodes": healthy,
            },
        )

    return app


def _node_is_healthy(
    node: dict[str, Any], *, now: float, heartbeat_timeout_s: float
) -> bool:
    return (
        not node["disabled"]
        and bool(node["proxy_ok"])
        and (now - float(node["last_heartbeat"])) <= heartbeat_timeout_s
    )


def _healthy_node_count(
    nodes: Iterable[dict[str, Any]], *, now: float, heartbeat_timeout_s: float
) -> int:
    return sum(
        1
        for node in nodes
        if _node_is_healthy(
            node, now=now, heartbeat_timeout_s=heartbeat_timeout_s
        )
    )


def _metric_label(value: Any) -> str:
    text = str(value)
    return (
        text.replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace('"', '\\"')
    )


def _metrics_text(store: Store, settings: Settings, *, now: float) -> str:
    nodes = store.list_nodes()
    active_slots = store.active_slots_by_node(now)
    cooldowns = store.list_active_cooldowns(now)
    active_leases = store.list_active_leases(now)
    grouped = _group_cooldowns(cooldowns)
    stale = sum(
        1
        for node in nodes
        if now - float(node["last_heartbeat"]) > settings.heartbeat_timeout_s
    )
    cooling = len(grouped)
    drained = sum(1 for node in nodes if node["disabled"])
    healthy = _healthy_node_count(
        nodes, now=now, heartbeat_timeout_s=settings.heartbeat_timeout_s
    )

    lines: list[str] = [
        "# HELP proxy_orchestrator_up Orchestrator process is serving.",
        "# TYPE proxy_orchestrator_up gauge",
        "proxy_orchestrator_up 1",
        "# HELP proxy_orchestrator_nodes Registered nodes.",
        "# TYPE proxy_orchestrator_nodes gauge",
        f"proxy_orchestrator_nodes {len(nodes)}",
        f"proxy_orchestrator_nodes_healthy {healthy}",
        f"proxy_orchestrator_nodes_stale {stale}",
        f"proxy_orchestrator_nodes_cooling {cooling}",
        f"proxy_orchestrator_nodes_drained {drained}",
        f"proxy_orchestrator_in_flight_slots {int(sum(active_slots.values()))}",
        f"proxy_orchestrator_active_leases {len(active_leases)}",
        (
            "proxy_orchestrator_total_capacity "
            f"{sum(int(n['max_slots']) for n in nodes if not n['disabled'])}"
        ),
        "# HELP proxy_orchestrator_reports_total Reports by outcome (retention window).",
        "# TYPE proxy_orchestrator_reports_total counter",
    ]

    since = now - settings.retention_days * 86400
    for outcome in OUTCOMES:
        count = store.count_events(kind="report", outcome=outcome, since=since)
        lines.append(
            f'proxy_orchestrator_reports_total{{outcome="{_metric_label(outcome)}"}} {count}'
        )

    lines.extend(
        [
            "# HELP proxy_orchestrator_node_proxy_ok Last probe result per node.",
            "# TYPE proxy_orchestrator_node_proxy_ok gauge",
        ]
    )
    for node in nodes:
        label = (
            f'node_id="{_metric_label(node["node_id"])}",'
            f'wg_ip="{_metric_label(node["wg_ip"])}"'
        )
        lines.append(
            f"proxy_orchestrator_node_proxy_ok{{{label}}} "
            f"{1 if node['proxy_ok'] else 0}"
        )
        lines.append(
            f"proxy_orchestrator_node_slots{{{label}}} "
            f"{active_slots.get(node['node_id'], 0)}"
        )
        lines.append(
            f"proxy_orchestrator_node_max_slots{{{label}}} {node['max_slots']}"
        )
        node_stale = (
            now - float(node["last_heartbeat"])
        ) > settings.heartbeat_timeout_s
        lines.append(
            f"proxy_orchestrator_node_stale{{{label}}} "
            f"{1 if node_stale else 0}"
        )
        lines.append(
            f"proxy_orchestrator_node_cooling{{{label}}} "
            f"{1 if grouped.get(node['node_id']) else 0}"
        )
        lines.append(
            f"proxy_orchestrator_node_disabled{{{label}}} "
            f"{1 if node['disabled'] else 0}"
        )
        if node["latency_ms"] is not None:
            lines.append(
                f"proxy_orchestrator_node_probe_latency_ms{{{label}}} "
                f"{node['latency_ms']}"
            )
    return "\n".join(lines) + "\n"


app = create_app()
