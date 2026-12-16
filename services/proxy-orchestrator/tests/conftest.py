from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from app import client_ip, create_app
from config import Settings

CONSUMER_TOKEN = "test-consumer-token"
ADMIN_TOKEN = "test-admin-token"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        db_path=str(tmp_path / "orchestrator.db"),
        consumer_token=CONSUMER_TOKEN,
        admin_token=ADMIN_TOKEN,
        heartbeat_timeout_s=90.0,
        heartbeat_interval_s=20,
        lease_ttl_default_s=600,
        lease_ttl_max_s=7200,
        lease_reaper_interval_s=3600.0,
        retention_days=7,
        event_prune_interval_s=3600.0,
        probe_enabled=False,
        probe_interval_s=3600.0,
        probe_timeout_s=1.0,
    )


@pytest.fixture
def app(settings: Settings):
    application = create_app(settings)
    yield application
    application.dependency_overrides.clear()


@pytest.fixture
def source(app) -> dict[str, str]:
    holder = {"ip": "10.10.0.11"}
    app.dependency_overrides[client_ip] = lambda: holder["ip"]
    return holder


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


def consumer_headers(token: str = CONSUMER_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def admin_headers(token: str = ADMIN_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def register(
    client: TestClient,
    source: dict[str, str],
    *,
    node_id: str = "node-a",
    wg_ip: str = "10.10.0.11",
    max_slots: int = 10,
    weight: float = 1.0,
    tags: list[str] | None = None,
    version: str = "test",
) -> dict:
    source["ip"] = wg_ip
    response = client.post(
        "/v1/nodes/register",
        json={
            "node_id": node_id,
            "wg_ip": wg_ip,
            "proxy_url": f"socks5://{wg_ip}:1080",
            "max_slots": max_slots,
            "weight": weight,
            "tags": ["uae"] if tags is None else tags,
            "version": version,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def make_lease(client: TestClient, **overrides):
    payload = {
        "client_id": "test-client",
        "retailer": "carrefour",
        "country": "UAE",
        "task_id": "task-1",
        "slots": 1,
    }
    payload.update(overrides)
    return client.post(
        "/v1/leases", json=payload, headers=consumer_headers()
    )


def make_lease_ok(client: TestClient, **overrides) -> dict:
    response = make_lease(client, **overrides)
    assert response.status_code == 201, response.text
    return response.json()


def report(client: TestClient, lease_id: str, outcome: str, **overrides):
    payload = {"outcome": outcome}
    payload.update(overrides)
    return client.post(
        f"/v1/leases/{lease_id}/report",
        json=payload,
        headers=consumer_headers(),
    )


def iso_to_ts(value: str) -> float:
    return (
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
        .replace(tzinfo=UTC)
        .timestamp()
    )
