"""Local health and telemetry helpers for the proxy node agent."""

from __future__ import annotations

import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class SystemSample:
    cpu: float
    mem: float
    uptime_s: float
    tunnel_handshake_age_s: float | None
    proxy_ok: bool


def read_mem_percent(path: str | Path = "/proc/meminfo") -> float:
    total_kb: int | None = None
    available_kb: int | None = None
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        key, _, rest = line.partition(":")
        fields = rest.split()
        if not fields:
            continue
        if key == "MemTotal":
            total_kb = int(fields[0])
        elif key == "MemAvailable":
            available_kb = int(fields[0])
    if total_kb is None or available_kb is None or total_kb <= 0:
        return 0.0
    used = max(0, total_kb - available_kb)
    return round(100.0 * used / total_kb, 2)


def read_uptime_s(path: str | Path = "/proc/uptime") -> float:
    raw = Path(path).read_text(encoding="utf-8").split()
    if not raw:
        return 0.0
    return round(max(0.0, float(raw[0])), 2)


def parse_cpu_totals(stat: str) -> tuple[int, int]:
    """Return (idle_total, total) from /proc/stat contents."""

    for line in stat.splitlines():
        if not line.startswith("cpu "):
            continue
        values = [int(value) for value in line.split()[1:]]
        if len(values) < 4:
            raise ValueError("invalid /proc/stat cpu line")
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        return idle, sum(values)
    raise ValueError("no cpu line in /proc/stat")


def read_cpu_percent(
    previous: tuple[int, int] | None,
    path: str | Path = "/proc/stat",
) -> tuple[float, tuple[int, int]]:
    idle, total = parse_cpu_totals(Path(path).read_text(encoding="utf-8"))
    current = (idle, total)
    if previous is None:
        return 0.0, current
    delta_total = total - previous[1]
    delta_idle = idle - previous[0]
    if delta_total <= 0:
        return 0.0, current
    busy = max(0, delta_total - max(0, delta_idle))
    return round(100.0 * busy / delta_total, 2), current


def parse_handshake_age(
    latest_handshakes: str,
    *,
    now: float | None = None,
) -> float | None:
    current = time.time() if now is None else now
    timestamps: list[int] = []
    for line in latest_handshakes.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        try:
            timestamp = int(parts[1])
        except ValueError:
            continue
        if timestamp > 0:
            timestamps.append(timestamp)
    if not timestamps:
        return None
    return round(max(0.0, current - max(timestamps)), 2)


def read_handshake_age_s(
    interface: str,
    *,
    now: float | None = None,
) -> float | None:
    try:
        completed = subprocess.run(
            ["wg", "show", interface, "latest-handshakes"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return parse_handshake_age(completed.stdout, now=now)


def check_socks(
    host: str,
    port: int,
    *,
    timeout_s: float = 2.0,
) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout_s) as conn:
            conn.settimeout(timeout_s)
            conn.sendall(b"\x05\x01\x00")
            reply = conn.recv(2)
    except OSError:
        return False
    return reply == b"\x05\x00"


class SampleCollector:
    def __init__(
        self,
        *,
        wg_interface: str,
        socks_host: str,
        socks_port: int,
        proc_stat: str = "/proc/stat",
        proc_meminfo: str = "/proc/meminfo",
        proc_uptime: str = "/proc/uptime",
    ) -> None:
        self._wg_interface = wg_interface
        self._socks_host = socks_host
        self._socks_port = socks_port
        self._proc_stat = proc_stat
        self._proc_meminfo = proc_meminfo
        self._proc_uptime = proc_uptime
        self._previous_cpu: tuple[int, int] | None = None

    def sample(self) -> SystemSample:
        cpu, self._previous_cpu = read_cpu_percent(self._previous_cpu, self._proc_stat)
        return SystemSample(
            cpu=cpu,
            mem=read_mem_percent(self._proc_meminfo),
            uptime_s=read_uptime_s(self._proc_uptime),
            tunnel_handshake_age_s=read_handshake_age_s(self._wg_interface),
            proxy_ok=check_socks(self._socks_host, self._socks_port),
        )
