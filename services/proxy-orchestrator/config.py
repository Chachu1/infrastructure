"""Environment-driven configuration for the proxy orchestrator."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field


def _env(env: Mapping[str, str], name: str, default: str) -> str:
    value = env.get(name)
    if value is None:
        return default
    return value.strip()


def _env_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _env_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc


def _first_set(env: Mapping[str, str], names: tuple[str, ...]) -> str | None:
    """Return the value of the first name that is set to a non-empty value."""

    for name in names:
        value = env.get(name)
        if value is not None and value.strip() != "":
            return value.strip()
    return None


def _env_multi(
    env: Mapping[str, str], names: tuple[str, ...], default: str
) -> str:
    value = _first_set(env, names)
    return default if value is None else value


def _env_bool_multi(
    env: Mapping[str, str], names: tuple[str, ...], default: bool
) -> bool:
    value = _first_set(env, names)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True, slots=True)
class Settings:
    """All runtime configuration.

    Secrets are marked ``repr=False`` so an accidental ``repr(settings)`` or
    dataclass log line never prints a bearer token.
    """

    db_path: str = "./proxy-orchestrator.db"
    consumer_token: str = field(default="", repr=False)
    admin_token: str = field(default="", repr=False)

    node_subnet: str = "10.10.0.0/24"
    heartbeat_timeout_s: float = 90.0
    heartbeat_interval_s: int = 25

    lease_ttl_default_s: int = 600
    lease_ttl_max_s: int = 7200
    lease_reaper_interval_s: float = 30.0

    retention_days: int = 7
    event_prune_interval_s: float = 3600.0

    probe_enabled: bool = True
    probe_interval_s: float = 60.0
    probe_canary_host: str = "ifconfig.me"
    probe_canary_port: int = 80
    probe_timeout_s: float = 10.0

    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env

        canary_host = _env(env, "PROXY_ORCHESTRATOR_PROBE_CANARY_HOST", "ifconfig.me")
        canary_port = _env_int(env, "PROXY_ORCHESTRATOR_PROBE_CANARY_PORT", 80)
        canary = _env_multi(
            env,
            ("PROXY_ORCHESTRATOR_CANARY", "PROXY_ORCHESTRATOR_PROBE_CANARY"),
            "",
        )
        if canary:
            host, sep, port = canary.rpartition(":")
            if not sep or not host:
                raise ValueError(
                    "PROXY_ORCHESTRATOR_CANARY must be host:port"
                )
            canary_host = host
            try:
                canary_port = int(port)
            except ValueError as exc:
                raise ValueError(
                    "PROXY_ORCHESTRATOR_CANARY port must be an integer"
                ) from exc

        settings = cls(
            db_path=_env_multi(
                env,
                ("PROXY_ORCHESTRATOR_DB", "PROXY_ORCHESTRATOR_DB_PATH"),
                "./proxy-orchestrator.db",
            ),
            consumer_token=env.get("PROXY_ORCHESTRATOR_TOKEN", "").strip(),
            admin_token=env.get("PROXY_ORCHESTRATOR_ADMIN_TOKEN", "").strip(),
            node_subnet=_env(
                env, "PROXY_ORCHESTRATOR_NODE_SUBNET", "10.10.0.0/24"
            ),
            heartbeat_timeout_s=_env_float(
                env, "PROXY_ORCHESTRATOR_HEARTBEAT_TIMEOUT_S", 90.0
            ),
            heartbeat_interval_s=_env_int(
                env, "PROXY_ORCHESTRATOR_HEARTBEAT_INTERVAL_S", 25
            ),
            lease_ttl_default_s=_env_int(
                env, "PROXY_ORCHESTRATOR_LEASE_TTL_DEFAULT_S", 600
            ),
            lease_ttl_max_s=_env_int(
                env, "PROXY_ORCHESTRATOR_LEASE_TTL_MAX_S", 7200
            ),
            lease_reaper_interval_s=_env_float(
                env, "PROXY_ORCHESTRATOR_LEASE_REAPER_INTERVAL_S", 30.0
            ),
            retention_days=_env_int(
                env, "PROXY_ORCHESTRATOR_RETENTION_DAYS", 7
            ),
            event_prune_interval_s=_env_float(
                env, "PROXY_ORCHESTRATOR_EVENT_PRUNE_INTERVAL_S", 3600.0
            ),
            probe_enabled=_env_bool_multi(
                env,
                (
                    "PROXY_ORCHESTRATOR_ENABLE_PROBE",
                    "PROXY_ORCHESTRATOR_PROBE_ENABLED",
                ),
                True,
            ),
            probe_interval_s=_env_float(
                env, "PROXY_ORCHESTRATOR_PROBE_INTERVAL_S", 60.0
            ),
            probe_canary_host=canary_host,
            probe_canary_port=canary_port,
            probe_timeout_s=_env_float(
                env, "PROXY_ORCHESTRATOR_PROBE_TIMEOUT_S", 10.0
            ),
            log_level=_env(env, "PROXY_ORCHESTRATOR_LOG_LEVEL", "INFO").upper(),
        )

        if settings.lease_ttl_default_s < 1:
            raise ValueError("lease TTL default must be >= 1 second")
        if settings.lease_ttl_max_s < 1:
            raise ValueError("lease TTL max must be >= 1 second")
        if settings.lease_ttl_default_s > settings.lease_ttl_max_s:
            raise ValueError("lease TTL default must be <= lease TTL max")
        if settings.heartbeat_timeout_s <= 0:
            raise ValueError("heartbeat timeout must be > 0")
        if settings.retention_days < 1:
            raise ValueError("retention days must be >= 1")
        if settings.probe_interval_s <= 0:
            raise ValueError("probe interval must be > 0")
        if settings.probe_timeout_s <= 0:
            raise ValueError("probe timeout must be > 0")
        if settings.event_prune_interval_s <= 0:
            raise ValueError("event prune interval must be > 0")
        if not (1 <= settings.probe_canary_port <= 65535):
            raise ValueError("probe canary port must be 1..65535")
        return settings
