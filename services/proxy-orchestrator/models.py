"""Pydantic request/response models.

The wire format is intentionally small and stable; consumers are other
services, not browsers.
"""

from __future__ import annotations

import ipaddress
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator

Outcome = Literal["success", "blocked", "rate_limited", "transport_error", "empty"]
Scope = Literal["all", "retailer"]

NODE_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"


def validate_proxy_url(value: str) -> str:
    """Validate a SOCKS5 proxy URL (``socks5://`` or ``socks5h://``)."""

    value = value.strip()
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise ValueError("invalid proxy_url") from exc
    if parts.scheme not in {"socks5", "socks5h"}:
        raise ValueError("proxy_url scheme must be socks5:// or socks5h://")
    if not parts.hostname:
        raise ValueError("proxy_url must include a host")
    if parts.username is not None or parts.password is not None:
        raise ValueError("proxy_url must not contain credentials")
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        raise ValueError("proxy_url must not include a path, query or fragment")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("proxy_url has an invalid port") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("proxy_url port must be 1..65535")
    return value


def validate_ipv4(value: str) -> str:
    value = value.strip()
    try:
        addr = ipaddress.ip_address(value)
    except ValueError as exc:
        raise ValueError("must be a valid IP address") from exc
    if addr.version != 4:
        raise ValueError("must be an IPv4 address")
    return str(addr)


class RegisterRequest(BaseModel):
    node_id: str = Field(min_length=1, max_length=64, pattern=NODE_ID_PATTERN)
    wg_ip: str
    proxy_url: str
    max_slots: int = Field(ge=1, le=10000)
    weight: float = Field(default=1.0, gt=0, le=1000)
    tags: list[str] = Field(default_factory=list)
    version: str | None = Field(default=None, max_length=64)

    @field_validator("wg_ip")
    @classmethod
    def _valid_ip(cls, value: str) -> str:
        return validate_ipv4(value)

    @field_validator("proxy_url")
    @classmethod
    def _valid_proxy_url(cls, value: str) -> str:
        return validate_proxy_url(value)

    @field_validator("tags")
    @classmethod
    def _valid_tags(cls, tags: list[str]) -> list[str]:
        cleaned: list[str] = []
        for tag in tags:
            tag = tag.strip()
            if not tag:
                raise ValueError("tags must not contain empty values")
            if len(tag) > 64:
                raise ValueError("tags must be at most 64 characters")
            if tag not in cleaned:
                cleaned.append(tag)
        return cleaned


class RegisterResponse(BaseModel):
    node_id: str
    heartbeat_interval_s: int


class HeartbeatRequest(BaseModel):
    slots_in_use: int | None = Field(default=None, ge=0, le=100000)
    cpu: float | None = Field(default=None, ge=0)
    mem: float | None = Field(default=None, ge=0)
    uptime_s: float | None = Field(default=None, ge=0)
    tunnel_handshake_age_s: float | None = Field(default=None, ge=0)
    proxy_ok: bool | None = None
    egress_ip: str | None = None
    version: str | None = Field(default=None, max_length=64)

    @field_validator("egress_ip")
    @classmethod
    def _valid_egress_ip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        try:
            return str(ipaddress.ip_address(value))
        except ValueError as exc:
            raise ValueError("egress_ip must be a valid IP address") from exc


class HeartbeatResponse(BaseModel):
    ok: bool = True
    server_time: str


class LeaseRequest(BaseModel):
    client_id: str = Field(min_length=1, max_length=128)
    retailer: str = Field(min_length=1, max_length=64)
    country: str = Field(min_length=1, max_length=64)
    task_id: str = Field(min_length=1, max_length=256)
    slots: int = Field(default=1, ge=1, le=10000)
    ttl_s: int | None = Field(default=None, ge=1)
    affinity_key: str | None = Field(default=None, min_length=1, max_length=256)
    required_tags: list[str] = Field(default_factory=list)

    @field_validator("retailer", "country", "client_id", "task_id")
    @classmethod
    def _strip(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value

    @field_validator("required_tags")
    @classmethod
    def _valid_required_tags(cls, tags: list[str]) -> list[str]:
        cleaned: list[str] = []
        for tag in tags:
            tag = tag.strip()
            if not tag:
                raise ValueError("required_tags must not contain empty values")
            if tag not in cleaned:
                cleaned.append(tag)
        return cleaned


class LeaseResponse(BaseModel):
    lease_id: str
    node_id: str
    proxy_url: str
    expires_at: str


class ReportRequest(BaseModel):
    outcome: Outcome
    http_status: int | None = Field(default=None, ge=100, le=599)
    detail: str | None = Field(default=None, max_length=2000)


class ReportResponse(BaseModel):
    ok: bool = True
    cooldown_until: str | None = None


class ExtendRequest(BaseModel):
    ttl_s: int = Field(ge=1)


class ExtendResponse(BaseModel):
    expires_at: str


class ReleaseResponse(BaseModel):
    ok: bool = True
    released: bool = True


class DrainRequest(BaseModel):
    disabled: bool
    reason: str | None = Field(default=None, max_length=500)


class CooldownRequest(BaseModel):
    scope: Scope
    retailer: str | None = Field(default=None, max_length=64)
    country: str | None = Field(default=None, max_length=64)
    duration_s: int = Field(ge=1, le=7 * 24 * 3600)
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _retailer_required_for_scope(self) -> CooldownRequest:
        if self.scope == "retailer" and not (self.retailer or "").strip():
            raise ValueError("retailer is required when scope=retailer")
        if self.scope == "all":
            self.retailer = None
            self.country = None
        else:
            self.retailer = (self.retailer or "").strip()
            self.country = (self.country or "").strip() or None
        return self


class CooldownClearRequest(BaseModel):
    scope: Scope
    retailer: str | None = Field(default=None, max_length=64)
    country: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def _retailer_required_for_scope(self) -> CooldownClearRequest:
        if self.scope == "retailer" and not (self.retailer or "").strip():
            raise ValueError("retailer is required when scope=retailer")
        if self.scope == "all":
            self.retailer = None
            self.country = None
        else:
            self.retailer = (self.retailer or "").strip()
            self.country = (self.country or "").strip() or None
        return self


class NodePatchRequest(BaseModel):
    weight: float | None = Field(default=None, gt=0, le=1000)
    max_slots: int | None = Field(default=None, ge=1, le=10000)
    tags: list[str] | None = None

    @field_validator("tags")
    @classmethod
    def _valid_tags(cls, tags: list[str] | None) -> list[str] | None:
        if tags is None:
            return None
        cleaned: list[str] = []
        for tag in tags:
            tag = tag.strip()
            if not tag:
                raise ValueError("tags must not contain empty values")
            if len(tag) > 64:
                raise ValueError("tags must be at most 64 characters")
            if tag not in cleaned:
                cleaned.append(tag)
        return cleaned

    @model_validator(mode="after")
    def _at_least_one(self) -> NodePatchRequest:
        if self.weight is None and self.max_slots is None and self.tags is None:
            raise ValueError("at least one of weight, max_slots, tags is required")
        return self
