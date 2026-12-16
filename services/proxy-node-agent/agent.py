#!/usr/bin/env python3
"""Proxy node agent.

Runs on each proxy node LXC. Registers the node with the private proxy
orchestrator over WireGuard and sends periodic heartbeats. The agent never
holds tokens or serves proxy traffic; node identity is the WireGuard source
address.
"""

from __future__ import annotations

import http.client
import json
import logging
import signal
import threading
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from config import DEFAULT_VERSION, Settings
from health import SampleCollector, SystemSample

logger = logging.getLogger("proxy-node-agent")

VERSION = DEFAULT_VERSION


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status: int
    body: dict[str, Any] | str


class OrchestratorClient:
    def __init__(self, base_url: str, *, timeout_s: float = 5.0) -> None:
        parts = urlsplit(base_url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("orchestrator url must be http(s)")
        self._scheme = parts.scheme
        self._host = parts.hostname
        self._port = parts.port
        self._base_path = parts.path.rstrip("/")
        self._timeout_s = timeout_s

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> HttpResponse:
        body = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        full_path = f"{self._base_path}{path}"
        conn_cls = (
            http.client.HTTPSConnection
            if self._scheme == "https"
            else http.client.HTTPConnection
        )
        conn = conn_cls(self._host, self._port, timeout=self._timeout_s)
        try:
            conn.request(method, full_path, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read()
        finally:
            conn.close()
        text = raw.decode("utf-8", errors="replace")
        parsed: dict[str, Any] | str = text
        if text:
            try:
                value = json.loads(text)
                if isinstance(value, dict):
                    parsed = value
            except json.JSONDecodeError:
                pass
        return HttpResponse(status=response.status, body=parsed)


class Agent:
    def __init__(
        self,
        settings: Settings,
        *,
        client: OrchestratorClient | None = None,
        collector: SampleCollector | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.settings = settings
        self.client = client or OrchestratorClient(
            settings.orchestrator_url, timeout_s=settings.request_timeout_s
        )
        self.collector = collector or SampleCollector(
            wg_interface=settings.wg_interface,
            socks_host=settings.socks_host,
            socks_port=settings.socks_port,
        )
        self.stop_event = stop_event or threading.Event()
        self.heartbeat_interval_s = settings.heartbeat_interval_s
        self.registered = False

    def register_payload(self) -> dict[str, Any]:
        return {
            "node_id": self.settings.node_id,
            "wg_ip": self.settings.wg_ip,
            "proxy_url": self.settings.proxy_url,
            "max_slots": self.settings.max_slots,
            "weight": self.settings.weight,
            "tags": list(self.settings.tags),
            "version": self.settings.version,
        }

    def heartbeat_payload(self, sample: SystemSample) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "cpu": sample.cpu,
            "mem": sample.mem,
            "uptime_s": sample.uptime_s,
            "version": self.settings.version,
        }
        if sample.tunnel_handshake_age_s is not None:
            payload["tunnel_handshake_age_s"] = sample.tunnel_handshake_age_s
        # The orchestrator probe owns proxy_ok/egress_ip when the proxy works.
        # Only report a failure here so a local SOCKS outage is not masked by
        # heartbeat timing.
        if not sample.proxy_ok:
            payload["proxy_ok"] = False
        return payload

    def register(self) -> None:
        response = self.client.request(
            "POST", "/v1/nodes/register", self.register_payload()
        )
        if response.status != 200:
            raise RuntimeError(
                f"register failed: HTTP {response.status}: {response.body}"
            )
        body = response.body if isinstance(response.body, dict) else {}
        interval = body.get("heartbeat_interval_s")
        if isinstance(interval, int) and interval > 0:
            self.heartbeat_interval_s = interval
        logger.info(
            "registered node_id=%s wg_ip=%s heartbeat_interval_s=%s",
            self.settings.node_id,
            self.settings.wg_ip,
            self.heartbeat_interval_s,
        )

    def heartbeat(self, sample: SystemSample) -> str:
        response = self.client.request(
            "POST",
            f"/v1/nodes/{self.settings.node_id}/heartbeat",
            self.heartbeat_payload(sample),
        )
        if response.status == 404:
            return "reregister"
        if response.status != 200:
            raise RuntimeError(
                f"heartbeat failed: HTTP {response.status}: {response.body}"
            )
        return "ok"

    def _wait(self, seconds: float) -> None:
        if seconds > 0:
            self.stop_event.wait(seconds)

    def run(self) -> None:
        backoff = self.settings.retry_min_s
        while not self.stop_event.is_set():
            sample = self.collector.sample()
            if not sample.proxy_ok:
                logger.warning("local SOCKS check failed; reporting proxy_ok=false")
            try:
                if not self.registered:
                    self.register()
                    self.registered = True
                result = self.heartbeat(sample)
                if result == "reregister":
                    logger.warning("orchestrator no longer has node; re-registering")
                    self.registered = False
                    continue
                backoff = self.settings.retry_min_s
                self._wait(self.heartbeat_interval_s)
            except (OSError, RuntimeError, http.client.HTTPException) as exc:
                logger.warning("orchestrator request failed: %s", exc)
                self._wait(backoff)
                backoff = min(backoff * 2, self.settings.retry_max_s)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    settings = Settings.from_env()
    agent = Agent(settings)

    def _handle_signal(_signum: int, _frame: object) -> None:
        logger.info("shutdown requested")
        agent.stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    logger.info(
        "starting proxy-node-agent node_id=%s wg_ip=%s orchestrator=%s version=%s",
        settings.node_id,
        settings.wg_ip,
        settings.orchestrator_url,
        settings.version,
    )
    agent.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
