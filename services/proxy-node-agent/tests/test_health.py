from __future__ import annotations

from health import (
    parse_cpu_totals,
    parse_handshake_age,
    read_cpu_percent,
    read_mem_percent,
    read_uptime_s,
)


def test_read_mem_percent(tmp_path) -> None:
    path = tmp_path / "meminfo"
    path.write_text("MemTotal: 1000 kB\nMemAvailable: 250 kB\n", encoding="utf-8")
    assert read_mem_percent(path) == 75.0


def test_read_uptime_s(tmp_path) -> None:
    path = tmp_path / "uptime"
    path.write_text("12345.67 999.00\n", encoding="utf-8")
    assert read_uptime_s(path) == 12345.67


def test_read_cpu_percent(tmp_path) -> None:
    path = tmp_path / "stat"
    path.write_text("cpu 100 0 100 800 0 0 0 0 0 0\n", encoding="utf-8")
    _idle, total = parse_cpu_totals(path.read_text(encoding="utf-8"))
    assert total == 1000
    first, prev = read_cpu_percent(None, path)
    assert first == 0.0
    assert prev[1] == 1000

    path.write_text("cpu 300 0 200 900 0 0 0 0 0 0\n", encoding="utf-8")
    second, prev2 = read_cpu_percent(prev, path)
    assert second == 75.0
    assert prev2[1] == 1400


def test_parse_handshake_age() -> None:
    output = "pub1\t1000\npub2\t1040\npub3\t0\n"
    assert parse_handshake_age(output, now=1100.0) == 60.0
    assert parse_handshake_age("pub1\t0\n", now=1100.0) is None
    assert parse_handshake_age("", now=1100.0) is None
