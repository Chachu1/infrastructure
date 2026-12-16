"""Minimal SOCKS5 canary probe.

The orchestrator uses this to prove a node's proxy works and to learn the
residential egress IP. It is intentionally tiny: no authentication, no TLS, no
third-party client.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_HEADER_END = b"\r\n\r\n"


@dataclass(frozen=True, slots=True)
class ProbeResult:
    ok: bool
    egress_ip: str | None = None
    latency_ms: float | None = None
    error: str | None = None


def parse_proxy_url(proxy_url: str) -> tuple[str, int]:
    parts = urlsplit(proxy_url)
    if parts.scheme not in {"socks5", "socks5h"}:
        raise ValueError("proxy_url scheme must be socks5:// or socks5h://")
    host = parts.hostname
    if not host:
        raise ValueError("proxy_url must include a host")
    port = parts.port or 1080
    if not (1 <= port <= 65535):
        raise ValueError("proxy_url port must be 1..65535")
    return host, port


def _address_field(host: str) -> tuple[int, bytes]:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        encoded = host.encode("idna")
        if len(encoded) > 255:
            raise ValueError("canary host is too long for SOCKS5")
        return 0x03, bytes([len(encoded)]) + encoded
    if address.version == 4:
        return 0x01, address.packed
    return 0x04, address.packed


def _read_exact(reader: asyncio.StreamReader, count: int) -> bytes:
    return reader.readexactly(count)


def _parse_http_ip(payload: bytes) -> str | None:
    """Extract the first plausible IP from a canary HTTP response."""

    head, _, body = payload.partition(_HEADER_END)
    status_line = head.split(b"\r\n", 1)[0] if head else b""
    text = body.decode("utf-8", errors="replace") if body else ""
    for match in _IPV4_RE.findall(text):
        try:
            address = ipaddress.ip_address(match)
        except ValueError:
            continue
        if address.version == 4 and not address.is_unspecified:
            return str(address)

    # Some canaries return a bare IP in the HTTP status line or a header.
    for match in _IPV4_RE.findall(
        status_line.decode("utf-8", errors="replace") + "\n" + text
    ):
        try:
            address = ipaddress.ip_address(match)
        except ValueError:
            continue
        return str(address)
    return None


async def _connect_through_socks(
    target_host: str,
    target_port: int,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    writer.write(b"\x05\x01\x00")  # SOCKS5, one method: no auth
    await writer.drain()
    greeting = await _read_exact(reader, 2)
    if greeting != b"\x05\x00":
        raise OSError("SOCKS5 proxy rejected the no-auth method")

    address_type, address_bytes = _address_field(target_host)
    request = (
        b"\x05\x01\x00"
        + bytes([address_type])
        + address_bytes
        + int(target_port).to_bytes(2, "big")
    )
    writer.write(request)
    await writer.drain()

    reply = await _read_exact(reader, 4)
    if len(reply) != 4 or reply[0] != 0x05:
        raise OSError("invalid SOCKS5 reply")
    if reply[1] != 0x00:
        raise OSError(f"SOCKS5 CONNECT failed with code {reply[1]}")

    # Consume the bound address before speaking HTTP.
    if reply[3] == 0x01:
        await _read_exact(reader, 4 + 2)
    elif reply[3] == 0x03:
        length = (await _read_exact(reader, 1))[0]
        await _read_exact(reader, length + 2)
    elif reply[3] == 0x04:
        await _read_exact(reader, 16 + 2)
    else:
        raise OSError("invalid SOCKS5 address type in reply")


async def _read_canary(reader: asyncio.StreamReader) -> bytes:
    """Read a bounded HTTP response from the canary."""

    payload = b""
    while len(payload) < 65536:
        chunk = await reader.read(4096)
        if not chunk:
            break
        payload += chunk
        if _parse_http_ip(payload) is not None:
            break
    return payload


async def socks5_probe(
    proxy_url: str,
    *,
    canary_host: str = "ifconfig.me",
    canary_port: int = 80,
    timeout_s: float = 10.0,
) -> ProbeResult:
    """Open a SOCKS5 CONNECT to the canary and return its observed exit IP."""

    started = time.perf_counter()
    writer: asyncio.StreamWriter | None = None
    try:
        proxy_host, proxy_port = parse_proxy_url(proxy_url)
        async with asyncio.timeout(timeout_s):
            reader, writer = await asyncio.open_connection(proxy_host, proxy_port)
            await _connect_through_socks(
                canary_host,
                canary_port,
                reader,
                writer,
            )
            request = (
                f"GET / HTTP/1.1\r\n"
                f"Host: {canary_host}\r\n"
                "User-Agent: proxy-orchestrator-probe/1\r\n"
                "Accept: text/plain\r\n"
                "Connection: close\r\n"
                "\r\n"
            ).encode("ascii")
            writer.write(request)
            await writer.drain()
            payload = await _read_canary(reader)

        latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
        egress_ip = _parse_http_ip(payload)
        if not egress_ip:
            return ProbeResult(
                ok=False,
                latency_ms=latency_ms,
                error="canary response did not contain an IP",
            )
        return ProbeResult(ok=True, egress_ip=egress_ip, latency_ms=latency_ms)
    except TimeoutError:
        return ProbeResult(
            ok=False,
            latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
            error="probe timed out",
        )
    except (OSError, ValueError) as exc:
        message = str(exc).strip() or exc.__class__.__name__
        return ProbeResult(
            ok=False,
            latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
            error=f"probe failed: {message}"[:500],
        )
    finally:
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except (OSError, TimeoutError):
                pass
