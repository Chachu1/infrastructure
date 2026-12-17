"""Environment-driven configuration for the proxy node agent."""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

NODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
DEFAULT_VERSION = "0.1.0"


def _env(env: Mapping[str, str], name: str, default: str) -> str:
    value = env.get(name)
    return default if value is None else value.strip()


def _required(env: Mapping[str, str], name: str) -> str:
    value = _env(env, name, "")
    if not value:
        raise ValueError(f"{name} is required")
    return value


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc


def _canonical_country_tag(tag: str) -> str:
    code = tag.split(":", 1)[1].strip()
    if not re.fullmatch(r"[A-Za-z]{2}", code):
        raise ValueError("country tag must use a 2-letter ISO 3166-1 alpha-2 code")
    return f"country:{code.upper()}"


def _tags(env: Mapping[str, str], name: str) -> tuple[str, ...]:
    raw = env.get(name, "")
    cleaned: list[str] = []
    for item in raw.split(","):
        tag = item.strip()
        if not tag:
            continue
        if tag.lower().startswith("country:"):
            tag = _canonical_country_tag(tag)
        if len(tag) > 64:
            raise ValueError(f"{name} entries must be at most 64 characters")
        if tag not in cleaned:
            cleaned.append(tag)
    return tuple(cleaned)


def _country_tag(env: Mapping[str, str]) -> str | None:
    raw = _env(env, "PROXY_NODE_COUNTRY", "")
    if not raw:
        return None
    if not re.fullmatch(r"[A-Za-z]{2}", raw):
        raise ValueError(
            "PROXY_NODE_COUNTRY must be a 2-letter ISO 3166-1 alpha-2 code"
        )
    return f"country:{raw.upper()}"


@dataclass(frozen=True, slots=True)
class Settings:
    node_id: str
    orchestrator_url: str
    wg_ip: str
    proxy_url: str
    tags: tuple[str, ...]
    max_slots: int
    weight: float
    version: str
    wg_interface: str
    socks_host: str
    socks_port: int
    request_timeout_s: float
    heartbeat_interval_s: int
    retry_min_s: float
    retry_max_s: float

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env

        node_id = _required(env, "PROXY_NODE_ID")
        if not NODE_ID_RE.match(node_id):
            raise ValueError("PROXY_NODE_ID is not a valid node id")

        wg_ip = _required(env, "PROXY_NODE_WG_IP")
        try:
            address = ipaddress.ip_address(wg_ip)
        except ValueError as exc:
            raise ValueError("PROXY_NODE_WG_IP must be a valid IPv4 address") from exc
        if address.version != 4:
            raise ValueError("PROXY_NODE_WG_IP must be a valid IPv4 address")

        orchestrator_url = _env(
            env, "PROXY_NODE_ORCHESTRATOR_URL", "http://10.0.0.80:8080"
        )
        parts = urlsplit(orchestrator_url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("PROXY_NODE_ORCHESTRATOR_URL must be an http(s) URL")

        socks_port = _int(env, "PROXY_NODE_SOCKS_PORT", 1080)
        if not (1 <= socks_port <= 65535):
            raise ValueError("PROXY_NODE_SOCKS_PORT must be 1..65535")

        max_slots = _int(env, "PROXY_NODE_MAX_SLOTS", 1)
        if not (1 <= max_slots <= 10000):
            raise ValueError("PROXY_NODE_MAX_SLOTS must be 1..10000")

        weight = _float(env, "PROXY_NODE_WEIGHT", 1.0)
        if not (0 < weight <= 1000):
            raise ValueError("PROXY_NODE_WEIGHT must be > 0 and <= 1000")

        request_timeout_s = _float(env, "PROXY_NODE_REQUEST_TIMEOUT_S", 5.0)
        if request_timeout_s <= 0:
            raise ValueError("PROXY_NODE_REQUEST_TIMEOUT_S must be > 0")

        heartbeat_interval_s = _int(env, "PROXY_NODE_HEARTBEAT_INTERVAL_S", 25)
        if heartbeat_interval_s < 1:
            raise ValueError("PROXY_NODE_HEARTBEAT_INTERVAL_S must be >= 1")

        retry_min_s = _float(env, "PROXY_NODE_RETRY_MIN_S", 2.0)
        retry_max_s = _float(env, "PROXY_NODE_RETRY_MAX_S", 30.0)
        if retry_min_s <= 0 or retry_max_s < retry_min_s:
            raise ValueError(
                "PROXY_NODE_RETRY_MIN_S must be > 0 and <= PROXY_NODE_RETRY_MAX_S"
            )

        proxy_url = _env(
            env,
            "PROXY_NODE_PROXY_URL",
            f"socks5://{wg_ip}:{socks_port}",
        )

        tags = list(_tags(env, "PROXY_NODE_TAGS"))
        country_tag = _country_tag(env)
        if country_tag is not None:
            # Preserve existing site/capability tags and declare one canonical
            # country tag (replacing any legacy country:* entry).
            tags = [tag for tag in tags if not tag.startswith("country:")]
            tags.append(country_tag)

        return cls(
            node_id=node_id,
            orchestrator_url=orchestrator_url.rstrip("/"),
            wg_ip=str(address),
            proxy_url=proxy_url,
            tags=tuple(tags),
            max_slots=max_slots,
            weight=weight,
            version=_env(env, "PROXY_NODE_VERSION", DEFAULT_VERSION) or DEFAULT_VERSION,
            wg_interface=_env(env, "PROXY_NODE_WG_INTERFACE", "wg0") or "wg0",
            socks_host=_env(env, "PROXY_NODE_SOCKS_HOST", str(address)) or str(address),
            socks_port=socks_port,
            request_timeout_s=request_timeout_s,
            heartbeat_interval_s=heartbeat_interval_s,
            retry_min_s=retry_min_s,
            retry_max_s=retry_max_s,
        )
