from __future__ import annotations

from conftest import (
    CONSUMER_TOKEN,
    admin_headers,
    consumer_headers,
    iso_to_ts,
    make_lease,
    make_lease_ok,
    register,
    report,
)
from fastapi.testclient import TestClient

import app as app_module
from app import client_ip, create_app
from config import Settings
from db import utcnow
from probe import ProbeResult


def _approx(until: str, expected_s: float, tolerance: float = 8.0) -> None:
    delta = iso_to_ts(until) - utcnow()
    assert expected_s - tolerance <= delta <= expected_s + tolerance, (
        delta,
        expected_s,
    )


# --------------------------------------------------------------------- nodes
def test_register_validates_source_and_fields(client, source) -> None:
    source["ip"] = "10.10.0.12"
    response = client.post(
        "/v1/nodes/register",
        json={
            "node_id": "mismatch",
            "wg_ip": "10.10.0.11",
            "proxy_url": "socks5://10.10.0.11:1080",
            "max_slots": 4,
        },
    )
    assert response.status_code == 403

    source["ip"] = "10.10.1.5"
    response = client.post(
        "/v1/nodes/register",
        json={
            "node_id": "outside",
            "wg_ip": "10.10.1.5",
            "proxy_url": "socks5://10.10.1.5:1080",
            "max_slots": 4,
        },
    )
    assert response.status_code == 422

    source["ip"] = "10.10.0.1"
    response = client.post(
        "/v1/nodes/register",
        json={
            "node_id": "hub",
            "wg_ip": "10.10.0.1",
            "proxy_url": "socks5://10.10.0.1:1080",
            "max_slots": 4,
        },
    )
    assert response.status_code == 422

    source["ip"] = "10.10.0.11"
    response = client.post(
        "/v1/nodes/register",
        json={
            "node_id": "bad-proxy",
            "wg_ip": "10.10.0.11",
            "proxy_url": "http://10.10.0.11:8080",
            "max_slots": 4,
        },
    )
    assert response.status_code == 422

    body = register(client, source)
    assert body["node_id"] == "node-a"
    assert body["heartbeat_interval_s"] == 20

    response = client.post(
        "/v1/nodes/register",
        json={
            "node_id": "node-b",
            "wg_ip": "10.10.0.11",
            "proxy_url": "socks5://10.10.0.11:1080",
            "max_slots": 4,
        },
    )
    assert response.status_code == 409


def test_heartbeat_requires_matching_source(client, source) -> None:
    register(client, source)
    source["ip"] = "10.10.0.12"
    response = client.post(
        "/v1/nodes/node-a/heartbeat", json={"slots_in_use": 1}
    )
    assert response.status_code == 403

    source["ip"] = "10.10.0.11"
    response = client.post(
        "/v1/nodes/node-a/heartbeat",
        json={
            "slots_in_use": 2,
            "cpu": 12.5,
            "mem": 40.0,
            "uptime_s": 100,
            "tunnel_handshake_age_s": 3,
            "proxy_ok": True,
            "egress_ip": "203.0.113.10",
            "version": "1.2.3",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    assert "server_time" in response.json()

    response = client.post("/v1/nodes/missing/heartbeat", json={})
    assert response.status_code == 404


def test_heartbeat_proxy_ok_false_excludes_node(client, source) -> None:
    register(client, source)
    response = client.post(
        "/v1/nodes/node-a/heartbeat", json={"proxy_ok": False}
    )
    assert response.status_code == 200
    response = make_lease(client)
    assert response.status_code == 503
    assert response.json()["reason"] == "no_healthy_nodes"

    response = client.post(
        "/v1/nodes/node-a/heartbeat", json={"proxy_ok": True}
    )
    assert response.status_code == 200
    assert make_lease(client).status_code == 201


# ---------------------------------------------------------------------- auth
def test_consumer_and_admin_auth(client, source) -> None:
    register(client, source)

    assert client.post("/v1/leases", json={}).status_code == 401
    assert (
        client.post(
            "/v1/leases",
            json={
                "client_id": "c",
                "retailer": "carrefour",
                "country": "UAE",
                "task_id": "t",
            },
            headers=admin_headers(),
        ).status_code
        == 401
    )
    assert client.get("/v1/admin/status").status_code == 401
    assert (
        client.get(
            "/v1/admin/status", headers=consumer_headers()
        ).status_code
        == 401
    )
    assert (
        client.get("/v1/admin/status", headers=admin_headers()).status_code
        == 200
    )

    assert client.get("/health").status_code == 200
    assert client.get("/metrics").status_code == 401
    metrics = client.get("/metrics", headers=admin_headers())
    assert metrics.status_code == 200
    assert metrics.text.startswith("# HELP proxy_orchestrator_up")
    assert "proxy_orchestrator_nodes 1" in metrics.text

    bad = client.get(
        "/v1/admin/status",
        headers={"Authorization": f"Bearer {CONSUMER_TOKEN}x"},
    )
    assert bad.status_code == 401


def test_empty_tokens_return_500(tmp_path) -> None:
    settings = Settings(
        db_path=str(tmp_path / "state.db"),
        consumer_token="",
        admin_token="",
        probe_enabled=False,
        lease_reaper_interval_s=3600,
        event_prune_interval_s=3600,
        probe_interval_s=3600,
    )
    application = create_app(settings)
    holder = {"ip": "10.10.0.11"}
    application.dependency_overrides[client_ip] = lambda: holder["ip"]

    with TestClient(application) as test_client:
        register(test_client, holder)

        response = test_client.get("/v1/admin/status")
        assert response.status_code == 500
        assert "PROXY_ORCHESTRATOR_ADMIN_TOKEN" in response.json()["detail"]

        response = test_client.post(
            "/v1/leases",
            json={
                "client_id": "c",
                "retailer": "carrefour",
                "country": "UAE",
                "task_id": "t",
            },
        )
        assert response.status_code == 500
        assert "PROXY_ORCHESTRATOR_TOKEN" in response.json()["detail"]


# -------------------------------------------------------------------- leases
def test_lease_selection_and_capacity(client, source) -> None:
    register(client, source, max_slots=2)
    lease = make_lease_ok(client, slots=2, ttl_s=120)
    assert lease["node_id"] == "node-a"
    assert lease["proxy_url"] == "socks5://10.10.0.11:1080"
    assert iso_to_ts(lease["expires_at"]) > utcnow()

    response = make_lease(client, slots=1)
    assert response.status_code == 503
    assert response.json()["reason"] == "no_capacity"
    assert response.json()["retry_after_s"] > 0


def test_required_tags(client, source) -> None:
    register(client, source, tags=["ksa"])
    response = make_lease(client, required_tags=["uae"])
    assert response.status_code == 503
    assert response.json()["reason"] == "no_healthy_nodes"

    response = make_lease(client, required_tags=["ksa"])
    assert response.status_code == 201


def test_affinity_keeps_a_task_on_its_node(client, source) -> None:
    register(client, source, node_id="node-a", wg_ip="10.10.0.11", weight=10)
    register(client, source, node_id="node-b", wg_ip="10.10.0.12", weight=1)

    first = make_lease_ok(client, affinity_key="batch-1")
    assert first["node_id"] == "node-a"

    patched = client.patch(
        "/v1/admin/nodes/node-a",
        json={"weight": 0.1},
        headers=admin_headers(),
    )
    assert patched.status_code == 200

    sticky = make_lease_ok(client, affinity_key="batch-1")
    assert sticky["node_id"] == "node-a"

    fresh = make_lease_ok(client)
    assert fresh["node_id"] == "node-b"


def test_blocked_report_cools_only_that_node_and_retailer(
    client, source
) -> None:
    register(client, source, node_id="node-a", wg_ip="10.10.0.11", weight=10)
    register(client, source, node_id="node-b", wg_ip="10.10.0.12", weight=1)

    lease = make_lease_ok(client)
    assert lease["node_id"] == "node-a"

    response = report(client, lease["lease_id"], "blocked", http_status=403)
    assert response.status_code == 200
    _approx(response.json()["cooldown_until"], 1800)

    failover = make_lease_ok(client)
    assert failover["node_id"] == "node-b"

    # A different node is still eligible for the same retailer, and the cooled
    # node is still eligible for a different retailer.
    status = client.get("/v1/admin/status", headers=admin_headers()).json()
    node_a = next(node for node in status["nodes"] if node["node_id"] == "node-a")
    assert node_a["status"] == "cooling"
    assert node_a["cooldowns"][0]["retailer"] == "carrefour"
    assert node_a["cooldowns"][0]["source"] == "report"
    assert status["summary"]["blocked"] == 1


def test_blocked_backoff_and_success_reset(client, source) -> None:
    register(client, source)
    lease = make_lease_ok(client, ttl_s=3600)

    for expected in (1800, 3600, 7200, 14400, 21600, 21600):
        response = report(client, lease["lease_id"], "blocked")
        assert response.status_code == 200, response.text
        _approx(response.json()["cooldown_until"], expected)

    response = report(client, lease["lease_id"], "success")
    assert response.status_code == 200
    assert response.json()["cooldown_until"] is None

    status = client.get("/v1/admin/status", headers=admin_headers()).json()
    assert status["nodes"][0]["cooldowns"] == []

    response = report(client, lease["lease_id"], "blocked")
    assert response.status_code == 200
    _approx(response.json()["cooldown_until"], 1800)


def test_rate_limited_and_transport_error_cooldowns(client, source) -> None:
    register(client, source)

    lease = make_lease_ok(client)
    response = report(client, lease["lease_id"], "rate_limited", http_status=429)
    assert response.status_code == 200
    _approx(response.json()["cooldown_until"], 600)
    assert make_lease(client).json()["reason"] == "all_nodes_cooling"

    cleared = client.post(
        "/v1/admin/nodes/node-a/cooldown/clear",
        json={"scope": "all"},
        headers=admin_headers(),
    )
    assert cleared.status_code == 200
    assert cleared.json()["cleared"] == 1

    lease = make_lease_ok(client)
    response = report(client, lease["lease_id"], "transport_error")
    assert response.status_code == 200
    _approx(response.json()["cooldown_until"], 120)

    status = client.get("/v1/admin/status", headers=admin_headers()).json()
    cooldown = status["nodes"][0]["cooldowns"][0]
    assert cooldown["scope"] == "all"
    assert cooldown["retailer"] is None
    # Node-wide cooling blocks every retailer.
    assert (
        make_lease(client, retailer="swas", country="KSA").status_code == 503
    )


def test_empty_report_does_not_cool(client, source) -> None:
    register(client, source)
    lease = make_lease_ok(client)
    response = report(client, lease["lease_id"], "empty", http_status=404)
    assert response.status_code == 200
    assert response.json()["cooldown_until"] is None
    assert make_lease(client).status_code == 201


def test_blocked_report_removes_affinity_for_failover(client, source) -> None:
    register(client, source, node_id="node-a", wg_ip="10.10.0.11", weight=10)
    register(client, source, node_id="node-b", wg_ip="10.10.0.12", weight=1)

    lease = make_lease_ok(client, affinity_key="batch-9")
    assert lease["node_id"] == "node-a"

    response = report(client, lease["lease_id"], "blocked")
    assert response.status_code == 200

    retry = make_lease_ok(client, affinity_key="batch-9")
    assert retry["node_id"] == "node-b"


def test_release_frees_capacity_and_affinity(client, source, app) -> None:
    register(client, source, max_slots=1)
    lease = make_lease_ok(client, affinity_key="task-release")
    assert client.post(
        "/v1/leases/missing/release", headers=consumer_headers()
    ).status_code == 404
    assert make_lease(client).json()["reason"] == "no_capacity"

    store = app.state.store
    assert store.get_affinity("task-release") is not None

    response = client.post(
        f"/v1/leases/{lease['lease_id']}/release",
        headers=consumer_headers(),
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True, "released": True}
    assert store.get_affinity("task-release") is None

    status = client.get("/v1/admin/status", headers=admin_headers()).json()
    assert status["summary"]["active_leases"] == 0
    assert status["summary"]["in_flight_slots"] == 0

    again = make_lease_ok(client, affinity_key="task-release")
    assert again["node_id"] == "node-a"

    events = client.get(
        "/v1/admin/events?limit=100", headers=admin_headers()
    ).json()["events"]
    released = [event for event in events if event["outcome"] == "release"]
    assert len(released) == 1
    assert released[0]["kind"] == "lease"
    assert released[0]["retailer"] == "carrefour"
    assert released[0]["country"] == "UAE"


def test_release_requires_consumer_auth(client, source) -> None:
    register(client, source)
    lease = make_lease_ok(client)
    response = client.post(f"/v1/leases/{lease['lease_id']}/release")
    assert response.status_code == 401
    response = client.post(
        f"/v1/leases/{lease['lease_id']}/release",
        headers=admin_headers(),
    )
    assert response.status_code == 401


def test_expired_cleanup_removes_affinity(client, source, app) -> None:
    register(client, source)
    store = app.state.store
    now = utcnow()
    store.create_lease(
        lease_id="expired-lease",
        client_id="test-client",
        retailer="carrefour",
        country="UAE",
        task_id="expired-task",
        slots=1,
        node_id="node-a",
        affinity_key="task-expired",
        required_tags=[],
        created_at=now - 100,
        expires_at=now - 1,
    )
    store.upsert_affinity("task-expired", "node-a", "expired-lease", now)

    assert store.get_affinity("task-expired") is not None
    assert store.delete_expired_leases(now) == 1
    assert store.get_lease("expired-lease") is None
    assert store.get_affinity("task-expired") is None

    events = store.list_events(limit=100)
    expired = [event for event in events if event["outcome"] == "expire"]
    assert len(expired) == 1
    assert expired[0]["kind"] == "lease"
    assert expired[0]["node_id"] == "node-a"
    assert expired[0]["retailer"] == "carrefour"
    assert expired[0]["country"] == "UAE"


def test_preferred_env_names_win(tmp_path) -> None:
    preferred_db = tmp_path / "preferred.db"
    fallback_db = tmp_path / "fallback.db"
    settings = Settings.from_env(
        {
            "PROXY_ORCHESTRATOR_DB": str(preferred_db),
            "PROXY_ORCHESTRATOR_DB_PATH": str(fallback_db),
            "PROXY_ORCHESTRATOR_CANARY": "canary.example:8080",
            "PROXY_ORCHESTRATOR_PROBE_CANARY": "fallback.example:9090",
            "PROXY_ORCHESTRATOR_ENABLE_PROBE": "false",
            "PROXY_ORCHESTRATOR_PROBE_ENABLED": "true",
        }
    )
    assert settings.db_path == str(preferred_db)
    assert settings.probe_canary_host == "canary.example"
    assert settings.probe_canary_port == 8080
    assert settings.probe_enabled is False


def test_fallback_env_names_still_work(tmp_path) -> None:
    fallback_db = tmp_path / "fallback.db"
    settings = Settings.from_env(
        {
            "PROXY_ORCHESTRATOR_DB_PATH": str(fallback_db),
            "PROXY_ORCHESTRATOR_PROBE_CANARY": "fallback.example:9090",
            "PROXY_ORCHESTRATOR_PROBE_ENABLED": "false",
        }
    )
    assert settings.db_path == str(fallback_db)
    assert settings.probe_canary_host == "fallback.example"
    assert settings.probe_canary_port == 9090
    assert settings.probe_enabled is False


def test_extend_validates_and_caps(client, source) -> None:
    register(client, source)
    lease = make_lease_ok(client, ttl_s=60)

    response = client.post(
        f"/v1/leases/{lease['lease_id']}/extend",
        json={"ttl_s": 120},
        headers=consumer_headers(),
    )
    assert response.status_code == 200
    extended = response.json()["expires_at"]
    assert iso_to_ts(extended) > iso_to_ts(lease["expires_at"])
    _approx(extended, 120)

    response = client.post(
        f"/v1/leases/{lease['lease_id']}/extend",
        json={"ttl_s": 10_000_000},
        headers=consumer_headers(),
    )
    assert response.status_code == 200
    _approx(response.json()["expires_at"], 7200)

    response = client.post(
        "/v1/leases/nope/extend",
        json={"ttl_s": 60},
        headers=consumer_headers(),
    )
    assert response.status_code == 404

    response = client.post(
        f"/v1/leases/{lease['lease_id']}/extend",
        json={"ttl_s": 0},
        headers=consumer_headers(),
    )
    assert response.status_code == 422


# --------------------------------------------------------------------- admin
def test_admin_drain_patch_and_delete(client, source) -> None:
    register(client, source, max_slots=4)

    response = client.post(
        "/v1/admin/nodes/node-a/drain",
        json={"disabled": True, "reason": "maintenance"},
        headers=admin_headers(),
    )
    assert response.status_code == 200
    assert response.json()["node"]["status"] == "drained"
    assert response.json()["node"]["disabled_reason"] == "maintenance"
    assert make_lease(client).status_code == 503

    response = client.post(
        "/v1/admin/nodes/node-a/drain",
        json={"disabled": False},
        headers=admin_headers(),
    )
    assert response.status_code == 200
    assert make_lease(client).status_code == 201

    response = client.patch(
        "/v1/admin/nodes/node-a",
        json={"weight": 2.5, "max_slots": 8, "tags": ["uae", "residential"]},
        headers=admin_headers(),
    )
    assert response.status_code == 200
    node = response.json()["node"]
    assert node["weight"] == 2.5
    assert node["max_slots"] == 8
    assert node["tags"] == ["residential", "uae"]

    response = client.delete(
        "/v1/admin/nodes/node-a", headers=admin_headers()
    )
    assert response.status_code == 200
    status = client.get("/v1/admin/status", headers=admin_headers()).json()
    assert status["nodes"] == []
    assert status["leases"] == []
    denied = make_lease(client)
    assert denied.status_code == 503
    assert denied.json()["reason"] == "no_nodes"

    events = client.get(
        "/v1/admin/events?limit=50", headers=admin_headers()
    ).json()["events"]
    assert any(event["outcome"] == "remove" for event in events)
    assert all(event["actor"] == "dashboard-api" for event in events if event["kind"] == "admin")


def test_admin_manual_cooldown_and_clear(client, source) -> None:
    register(client, source)

    response = client.post(
        "/v1/admin/nodes/node-a/cooldown",
        json={"scope": "all", "duration_s": 60, "reason": "smoke"},
        headers=admin_headers(),
    )
    assert response.status_code == 200
    assert response.json()["cooldown"]["source"] == "manual"
    assert response.json()["cooldown"]["scope"] == "all"
    assert make_lease(client).json()["reason"] == "all_nodes_cooling"

    response = client.post(
        "/v1/admin/nodes/node-a/cooldown/clear",
        json={"scope": "all"},
        headers=admin_headers(),
    )
    assert response.status_code == 200
    assert response.json()["cleared"] == 1
    assert make_lease(client).status_code == 201

    response = client.post(
        "/v1/admin/nodes/node-a/cooldown",
        json={
            "scope": "retailer",
            "retailer": "carrefour",
            "country": "UAE",
            "duration_s": 60,
        },
        headers=admin_headers(),
    )
    assert response.status_code == 200
    assert make_lease(client).status_code == 503
    assert make_lease(client, retailer="swas", country="KSA").status_code == 201

    response = client.post(
        "/v1/admin/nodes/node-a/cooldown/clear",
        json={"scope": "retailer", "retailer": "carrefour", "country": "UAE"},
        headers=admin_headers(),
    )
    assert response.status_code == 200
    assert response.json()["cleared"] == 1
    assert make_lease(client).status_code == 201

    response = client.post(
        "/v1/admin/nodes/node-a/cooldown",
        json={"scope": "retailer", "duration_s": 60},
        headers=admin_headers(),
    )
    assert response.status_code == 422


def test_admin_probe_updates_node_and_excludes_on_failure(
    client, source, monkeypatch
) -> None:
    register(client, source)

    async def ok_probe(proxy_url, **kwargs):
        return ProbeResult(ok=True, egress_ip="203.0.113.50", latency_ms=12.5)

    monkeypatch.setattr(app_module, "socks5_probe", ok_probe)
    response = client.post(
        "/v1/admin/nodes/node-a/probe", headers=admin_headers()
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["egress_ip"] == "203.0.113.50"
    assert body["latency_ms"] == 12.5

    status = client.get("/v1/admin/status", headers=admin_headers()).json()
    node = status["nodes"][0]
    assert node["egress_ip"] == "203.0.113.50"
    assert node["latency_ms"] == 12.5
    assert node["proxy_ok"] is True

    async def failing_probe(proxy_url, **kwargs):
        return ProbeResult(ok=False, error="connection refused")

    monkeypatch.setattr(app_module, "socks5_probe", failing_probe)
    response = client.post(
        "/v1/admin/nodes/node-a/probe", headers=admin_headers()
    )
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert make_lease(client).json()["reason"] == "no_healthy_nodes"

    events = client.get(
        "/v1/admin/events?limit=50", headers=admin_headers()
    ).json()["events"]
    assert sum(1 for event in events if event["kind"] == "probe") == 2


# ------------------------------------------------------------------ status
def test_status_events_and_timeseries(client, source) -> None:
    register(client, source)
    client.post(
        "/v1/nodes/node-a/heartbeat",
        json={"slots_in_use": 1, "egress_ip": "203.0.113.10"},
    )
    lease = make_lease_ok(client)
    report(client, lease["lease_id"], "success", http_status=200)
    report(client, lease["lease_id"], "blocked", http_status=403)

    status = client.get(
        "/v1/admin/status?window=7d", headers=admin_headers()
    ).json()
    assert status["summary"]["nodes_total"] == 1
    assert status["summary"]["nodes_healthy"] == 1
    assert status["summary"]["active_leases"] == 1
    assert status["summary"]["in_flight_slots"] == 1
    assert status["summary"]["blocked"] == 1
    assert status["summary"]["success"] == 1
    assert status["summary"]["total_reports"] == 2
    assert status["nodes"][0]["active_slots"] == 1
    assert status["leases"][0]["lease_id"] == lease["lease_id"]
    assert status["events"]

    first_page = client.get(
        "/v1/admin/events?limit=2", headers=admin_headers()
    ).json()
    assert len(first_page["events"]) == 2
    assert first_page["next_before"] is not None
    second_page = client.get(
        f"/v1/admin/events?limit=2&before={first_page['next_before']}",
        headers=admin_headers(),
    ).json()
    assert second_page["events"]
    assert all(
        event["id"] < first_page["next_before"]
        for event in second_page["events"]
    )

    series = client.get(
        "/v1/admin/timeseries?hours=24&bucket=1h", headers=admin_headers()
    ).json()
    assert series["hours"] == 24
    assert series["bucket"] == "1h"
    assert len(series["buckets"]) == 24
    assert sum(bucket["report_count"] for bucket in series["buckets"]) == 2
    assert sum(bucket["blocked"] for bucket in series["buckets"]) == 1
    assert sum(bucket["success"] for bucket in series["buckets"]) == 1
    assert sum(bucket["lease_count"] for bucket in series["buckets"]) >= 1
    assert any(bucket["report_count"] == 0 for bucket in series["buckets"])

    week = client.get(
        "/v1/admin/timeseries?hours=168&bucket=6h", headers=admin_headers()
    ).json()
    assert len(week["buckets"]) == 28

    assert (
        client.get(
            "/v1/admin/timeseries?hours=24&bucket=2h",
            headers=admin_headers(),
        ).status_code
        == 422
    )
    assert (
        client.get(
            "/v1/admin/status?window=lol", headers=admin_headers()
        ).status_code
        == 422
    )

    short = client.get(
        "/v1/admin/timeseries?hours=24&bucket=1d", headers=admin_headers()
    ).json()
    assert short["buckets"]


def test_event_retention_prune(app, client, source) -> None:
    register(client, source)
    store = app.state.store
    old_ts = utcnow() - 8 * 86400
    old_id = store.add_event("probe", ts=old_ts, detail="too old")
    recent_id = store.add_event("probe", detail="recent")

    removed = store.prune_events(utcnow() - 7 * 86400)
    assert removed == 1
    ids = {event["id"] for event in store.list_events(limit=100)}
    assert old_id not in ids
    assert recent_id in ids


def test_ready_reports_aggregate_fleet_health(client, source) -> None:
    # Empty fleet is not ready.
    response = client.get("/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "healthy_nodes": 0}

    register(client, source, max_slots=1)
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "healthy_nodes": 1}
    assert "node_id" not in response.json()
    assert "wg_ip" not in response.json()

    # Capacity exhaustion and cooldowns are transient/scoped: still ready.
    lease = make_lease_ok(client)
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json()["healthy_nodes"] == 1
    response = client.post(
        "/v1/admin/nodes/node-a/cooldown",
        headers=admin_headers(),
        json={
            "scope": "retailer",
            "retailer": "carrefour",
            "country": "UAE",
            "duration_s": 60,
        },
    )
    assert response.status_code == 200
    assert client.get("/ready").status_code == 200
    report(client, lease["lease_id"], "success")

    # Draining removes the node from readiness.
    response = client.post(
        "/v1/admin/nodes/node-a/drain",
        headers=admin_headers(),
        json={"disabled": True, "reason": "maintenance"},
    )
    assert response.status_code == 200
    assert client.get("/ready").status_code == 503
    response = client.post(
        "/v1/admin/nodes/node-a/drain",
        headers=admin_headers(),
        json={"disabled": False},
    )
    assert response.status_code == 200
    assert client.get("/ready").status_code == 200

    # Last probe failure removes the node.
    response = client.post(
        "/v1/nodes/node-a/heartbeat", json={"proxy_ok": False}
    )
    assert response.status_code == 200
    assert client.get("/ready").status_code == 503
    response = client.post(
        "/v1/nodes/node-a/heartbeat", json={"proxy_ok": True}
    )
    assert response.status_code == 200
    assert client.get("/ready").status_code == 200


def test_ready_excludes_stale_nodes(client, source, monkeypatch) -> None:
    register(client, source)
    assert client.get("/ready").status_code == 200

    future = utcnow() + 1000
    monkeypatch.setattr(app_module, "utcnow", lambda: future)
    response = client.get("/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "healthy_nodes": 0}


def test_health_and_metrics(client, source) -> None:
    register(client, source)
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    metrics = client.get("/metrics", headers=admin_headers())
    assert metrics.status_code == 200
    assert "proxy_orchestrator_node_proxy_ok" in metrics.text
    assert "proxy_orchestrator_node_max_slots" in metrics.text
    assert "proxy_orchestrator_reports_total" in metrics.text

    status = client.get("/status", headers=admin_headers())
    assert status.status_code == 200
    assert status.json()["summary"]["nodes_total"] == 1

    missing = client.post(
        "/v1/admin/nodes/missing/drain",
        headers=admin_headers(),
        json={"disabled": True},
    )
    assert missing.status_code == 404
