from __future__ import annotations

from dataclasses import dataclass

from agent import Agent, HttpResponse
from config import Settings
from health import SystemSample


def make_settings(**overrides: object) -> Settings:
    values = {
        "node_id": "proxy-a",
        "orchestrator_url": "http://10.0.0.80:8080",
        "wg_ip": "10.10.0.11",
        "proxy_url": "socks5://10.10.0.11:1080",
        "tags": ("site-a",),
        "max_slots": 1,
        "weight": 1.0,
        "version": "0.1.0",
        "wg_interface": "wg0",
        "socks_host": "10.10.0.11",
        "socks_port": 1080,
        "request_timeout_s": 5.0,
        "heartbeat_interval_s": 25,
        "retry_min_s": 0.01,
        "retry_max_s": 0.02,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


@dataclass
class FakeClient:
    responses: list[HttpResponse]
    calls: list[tuple[str, str, dict | None]] = None  # type: ignore[assignment]
    on_call: object | None = None

    def __post_init__(self) -> None:
        if self.calls is None:
            self.calls = []

    def request(self, method: str, path: str, payload: dict | None = None) -> HttpResponse:
        self.calls.append((method, path, payload))
        if callable(self.on_call):
            self.on_call(len(self.calls))
        if not self.responses:
            raise AssertionError("unexpected orchestrator request")
        return self.responses.pop(0)


class FakeCollector:
    def __init__(self, samples: list[SystemSample]) -> None:
        self._samples = samples

    def sample(self) -> SystemSample:
        if len(self._samples) > 1:
            return self._samples.pop(0)
        return self._samples[0]


def sample(*, proxy_ok: bool = True, handshake: float | None = 12.5) -> SystemSample:
    return SystemSample(
        cpu=3.5,
        mem=40.0,
        uptime_s=3600.0,
        tunnel_handshake_age_s=handshake,
        proxy_ok=proxy_ok,
    )


def test_register_payload_and_interval_update() -> None:
    client = FakeClient([HttpResponse(200, {"node_id": "proxy-a", "heartbeat_interval_s": 15})])
    agent = Agent(make_settings(), client=client)  # type: ignore[arg-type]
    assert agent.register_payload() == {
        "node_id": "proxy-a",
        "wg_ip": "10.10.0.11",
        "proxy_url": "socks5://10.10.0.11:1080",
        "max_slots": 1,
        "weight": 1.0,
        "tags": ["site-a"],
        "version": "0.1.0",
    }
    agent.register()
    assert client.calls == [("POST", "/v1/nodes/register", agent.register_payload())]
    assert agent.heartbeat_interval_s == 15


def test_heartbeat_payload_only_reports_proxy_failure() -> None:
    agent = Agent(make_settings())
    healthy = agent.heartbeat_payload(sample(proxy_ok=True))
    assert healthy == {
        "cpu": 3.5,
        "mem": 40.0,
        "uptime_s": 3600.0,
        "version": "0.1.0",
        "tunnel_handshake_age_s": 12.5,
    }
    assert "proxy_ok" not in healthy
    assert "egress_ip" not in healthy

    failing = agent.heartbeat_payload(sample(proxy_ok=False, handshake=None))
    assert failing["proxy_ok"] is False
    assert "tunnel_handshake_age_s" not in failing


def test_heartbeat_404_requests_reregister() -> None:
    client = FakeClient([HttpResponse(404, {"detail": "node is not registered"})])
    agent = Agent(make_settings(), client=client)  # type: ignore[arg-type]
    assert agent.heartbeat(sample()) == "reregister"


def test_run_reregisters_after_orchestrator_state_loss() -> None:
    responses = [
        HttpResponse(200, {"node_id": "proxy-a", "heartbeat_interval_s": 1}),
        HttpResponse(404, {"detail": "node is not registered"}),
        HttpResponse(200, {"node_id": "proxy-a", "heartbeat_interval_s": 1}),
        HttpResponse(200, {"ok": True}),
    ]
    agent_ref: dict[str, Agent] = {}

    def stop_after_registration(call_number: int) -> None:
        if call_number == 4:
            agent_ref["agent"].stop_event.set()

    client = FakeClient(responses, on_call=stop_after_registration)
    agent = Agent(
        make_settings(),
        client=client,  # type: ignore[arg-type]
        collector=FakeCollector([sample()]),  # type: ignore[arg-type]
    )
    agent_ref["agent"] = agent
    agent.run()
    assert [path for _method, path, _payload in client.calls] == [
        "/v1/nodes/register",
        "/v1/nodes/proxy-a/heartbeat",
        "/v1/nodes/register",
        "/v1/nodes/proxy-a/heartbeat",
    ]
    assert agent.registered is True
