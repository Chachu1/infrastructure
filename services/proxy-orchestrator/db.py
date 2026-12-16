"""SQLite schema and storage helpers.

A single ``sqlite3.Connection`` is shared by request handler threads and the
background tasks. ``check_same_thread=False`` plus one ``RLock`` serializes all
access. WAL keeps readers cheap in the common case.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    node_id            TEXT PRIMARY KEY,
    wg_ip              TEXT NOT NULL UNIQUE,
    proxy_url          TEXT NOT NULL,
    max_slots          INTEGER NOT NULL,
    weight             REAL NOT NULL DEFAULT 1.0,
    tags               TEXT NOT NULL DEFAULT '[]',
    version            TEXT,
    disabled           INTEGER NOT NULL DEFAULT 0,
    disabled_reason    TEXT,
    registered_at      REAL NOT NULL,
    last_heartbeat     REAL NOT NULL,
    proxy_ok           INTEGER NOT NULL DEFAULT 1,
    egress_ip          TEXT,
    latency_ms         REAL,
    cpu                REAL,
    mem                REAL,
    uptime_s           REAL,
    handshake_age_s    REAL,
    slots_in_use       INTEGER,
    last_probe_at      REAL
);

CREATE TABLE IF NOT EXISTS leases (
    lease_id       TEXT PRIMARY KEY,
    client_id      TEXT NOT NULL,
    retailer       TEXT NOT NULL,
    country        TEXT NOT NULL,
    task_id        TEXT NOT NULL,
    slots          INTEGER NOT NULL,
    node_id        TEXT NOT NULL,
    affinity_key   TEXT,
    required_tags  TEXT NOT NULL DEFAULT '[]',
    created_at     REAL NOT NULL,
    expires_at     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS leases_node ON leases(node_id);
CREATE INDEX IF NOT EXISTS leases_expires ON leases(expires_at);

CREATE TABLE IF NOT EXISTS cooldowns (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id     TEXT NOT NULL,
    scope       TEXT NOT NULL CHECK(scope IN ('all', 'retailer')),
    retailer    TEXT NOT NULL DEFAULT '',
    country     TEXT NOT NULL DEFAULT '',
    until       REAL NOT NULL,
    reason      TEXT,
    source      TEXT NOT NULL DEFAULT 'report',
    streak      INTEGER NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    UNIQUE(node_id, scope, retailer, country)
);
CREATE INDEX IF NOT EXISTS cooldowns_node ON cooldowns(node_id);

CREATE TABLE IF NOT EXISTS affinities (
    affinity_key  TEXT PRIMARY KEY,
    node_id       TEXT NOT NULL,
    lease_id      TEXT,
    updated_at    REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           REAL NOT NULL,
    kind         TEXT NOT NULL,
    node_id      TEXT,
    retailer     TEXT,
    country      TEXT,
    outcome      TEXT,
    http_status  INTEGER,
    detail       TEXT,
    actor        TEXT
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS events_kind_ts ON events(kind, ts);
"""

_WINDOW_RE = re.compile(r"^\s*(\d+)\s*([smhd])\s*$", re.IGNORECASE)
_WINDOW_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def utcnow() -> float:
    return datetime.now(tz=UTC).timestamp()


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).strftime(_TS_FORMAT)


def parse_window_s(value: str) -> int:
    """Parse ``7d`` / ``24h`` / ``30m`` / ``45s`` into seconds."""

    match = _WINDOW_RE.match(value or "")
    if not match:
        raise ValueError("window must look like 7d, 24h, 30m or 45s")
    amount = int(match.group(1))
    seconds = amount * _WINDOW_UNITS[match.group(2).lower()]
    if seconds <= 0:
        raise ValueError("window must be greater than zero")
    return seconds


def _json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def node_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["tags"] = _json_list(item.get("tags"))
    item["disabled"] = bool(item.get("disabled"))
    item["proxy_ok"] = bool(item.get("proxy_ok"))
    return item


def lease_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["required_tags"] = _json_list(item.get("required_tags"))
    return item


def cooldown_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


def event_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


def serialize_node(
    node: dict[str, Any],
    *,
    now: float,
    heartbeat_timeout_s: float,
    active_slots: int = 0,
    cooldowns: Iterable[dict[str, Any]] = (),
) -> dict[str, Any]:
    cooldown_list = [serialize_cooldown(cd, now=now) for cd in cooldowns]
    stale = (now - float(node["last_heartbeat"])) > heartbeat_timeout_s
    cooling = bool(cooldown_list)
    if node["disabled"]:
        status = "drained"
    elif stale:
        status = "stale"
    elif cooling:
        status = "cooling"
    elif not node["proxy_ok"]:
        status = "unhealthy"
    else:
        status = "healthy"

    return {
        "node_id": node["node_id"],
        "wg_ip": node["wg_ip"],
        "proxy_url": node["proxy_url"],
        "max_slots": node["max_slots"],
        "weight": node["weight"],
        "tags": node["tags"],
        "version": node["version"],
        "status": status,
        "disabled": node["disabled"],
        "disabled_reason": node["disabled_reason"],
        "stale": stale,
        "cooling": cooling,
        "registered_at": iso_utc(node["registered_at"]),
        "last_heartbeat": iso_utc(node["last_heartbeat"]),
        "heartbeat_age_s": round(max(0.0, now - node["last_heartbeat"]), 3),
        "proxy_ok": node["proxy_ok"],
        "egress_ip": node["egress_ip"],
        "latency_ms": node["latency_ms"],
        "last_probe_at": (
            iso_utc(node["last_probe_at"])
            if node["last_probe_at"] is not None
            else None
        ),
        "cpu": node["cpu"],
        "mem": node["mem"],
        "uptime_s": node["uptime_s"],
        "tunnel_handshake_age_s": node["handshake_age_s"],
        "slots_reported": node["slots_in_use"],
        "active_slots": active_slots,
        "cooldowns": cooldown_list,
    }


def serialize_lease(lease: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
    item = {
        "lease_id": lease["lease_id"],
        "client_id": lease["client_id"],
        "retailer": lease["retailer"],
        "country": lease["country"],
        "task_id": lease["task_id"],
        "slots": lease["slots"],
        "node_id": lease["node_id"],
        "affinity_key": lease["affinity_key"],
        "required_tags": lease["required_tags"],
        "created_at": iso_utc(lease["created_at"]),
        "expires_at": iso_utc(lease["expires_at"]),
    }
    if now is not None:
        item["expires_in_s"] = round(max(0.0, lease["expires_at"] - now), 3)
    return item


def serialize_cooldown(cooldown: dict[str, Any], *, now: float) -> dict[str, Any]:
    return {
        "id": cooldown["id"],
        "node_id": cooldown["node_id"],
        "scope": cooldown["scope"],
        "retailer": cooldown["retailer"] or None,
        "country": cooldown["country"] or None,
        "until": iso_utc(cooldown["until"]),
        "remaining_s": round(max(0.0, cooldown["until"] - now), 3),
        "reason": cooldown["reason"],
        "source": cooldown["source"],
        "streak": cooldown["streak"],
        "created_at": iso_utc(cooldown["created_at"]),
        "updated_at": iso_utc(cooldown["updated_at"]),
    }


def serialize_event(event: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": event["id"],
        "ts": iso_utc(event["ts"]),
        "kind": event["kind"],
        "node_id": event["node_id"],
        "retailer": event["retailer"],
        "country": event["country"],
        "outcome": event["outcome"],
        "http_status": event["http_status"],
        "detail": event["detail"],
        "actor": event["actor"],
    }


class Store:
    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        if db_path not in {":memory:", ""}:
            Path(db_path).expanduser().resolve().parent.mkdir(
                parents=True, exist_ok=True
            )
        self.lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self.lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute("PRAGMA foreign_keys=ON")
        self.init_schema()

    # ------------------------------------------------------------------ setup
    def init_schema(self) -> None:
        with self.lock, self._conn:
            self._conn.executescript(SCHEMA)

    def close(self) -> None:
        with self.lock:
            self._conn.close()

    def ping(self) -> None:
        with self.lock:
            self._conn.execute("SELECT 1").fetchone()

    # ------------------------------------------------------------------ nodes
    def get_node(self, node_id: str) -> dict[str, Any] | None:
        with self.lock:
            row = self._conn.execute(
                "SELECT * FROM nodes WHERE node_id = ?", (node_id,)
            ).fetchone()
        return node_to_dict(row) if row else None

    def get_node_by_wg_ip(self, wg_ip: str) -> dict[str, Any] | None:
        with self.lock:
            row = self._conn.execute(
                "SELECT * FROM nodes WHERE wg_ip = ?", (wg_ip,)
            ).fetchone()
        return node_to_dict(row) if row else None

    def list_nodes(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self._conn.execute(
                "SELECT * FROM nodes ORDER BY node_id"
            ).fetchall()
        return [node_to_dict(row) for row in rows]

    def register_node(
        self,
        *,
        node_id: str,
        wg_ip: str,
        proxy_url: str,
        max_slots: int,
        weight: float,
        tags: Iterable[str],
        version: str | None,
        now: float,
    ) -> dict[str, Any]:
        """Insert or update a node.

        Re-registration preserves the admin drain state; a restarted agent must
        not silently undo a drain.
        """

        tags_json = json.dumps(sorted(set(tags)))
        try:
            with self.lock, self._conn:
                existing = self._conn.execute(
                    "SELECT node_id FROM nodes WHERE node_id = ?", (node_id,)
                ).fetchone()
                if existing:
                    self._conn.execute(
                        """
                        UPDATE nodes
                           SET wg_ip = ?, proxy_url = ?, max_slots = ?,
                               weight = ?, tags = ?, version = ?,
                               last_heartbeat = ?, proxy_ok = 1
                         WHERE node_id = ?
                        """,
                        (
                            wg_ip,
                            proxy_url,
                            max_slots,
                            weight,
                            tags_json,
                            version,
                            now,
                            node_id,
                        ),
                    )
                else:
                    self._conn.execute(
                        """
                        INSERT INTO nodes (
                            node_id, wg_ip, proxy_url, max_slots, weight, tags,
                            version, registered_at, last_heartbeat, proxy_ok
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                        """,
                        (
                            node_id,
                            wg_ip,
                            proxy_url,
                            max_slots,
                            weight,
                            tags_json,
                            version,
                            now,
                            now,
                        ),
                    )
        except sqlite3.IntegrityError as exc:
            raise ValueError("wg_ip is already registered to another node") from exc
        return self.get_node(node_id)  # type: ignore[return-value]

    def update_heartbeat(
        self,
        node_id: str,
        *,
        now: float,
        slots_in_use: int | None = None,
        cpu: float | None = None,
        mem: float | None = None,
        uptime_s: float | None = None,
        handshake_age_s: float | None = None,
        proxy_ok: bool | None = None,
        egress_ip: str | None = None,
        version: str | None = None,
    ) -> dict[str, Any] | None:
        assignments = ["last_heartbeat = ?"]
        values: list[Any] = [now]
        optional = {
            "slots_in_use": slots_in_use,
            "cpu": cpu,
            "mem": mem,
            "uptime_s": uptime_s,
            "handshake_age_s": handshake_age_s,
            "proxy_ok": None if proxy_ok is None else int(proxy_ok),
            "egress_ip": egress_ip,
            "version": version,
        }
        for column, value in optional.items():
            if value is not None:
                assignments.append(f"{column} = ?")
                values.append(value)
        values.append(node_id)
        with self.lock, self._conn:
            self._conn.execute(
                f"UPDATE nodes SET {', '.join(assignments)} WHERE node_id = ?",
                values,
            )
        return self.get_node(node_id)

    def update_probe(
        self,
        node_id: str,
        *,
        now: float,
        ok: bool,
        egress_ip: str | None,
        latency_ms: float | None,
    ) -> dict[str, Any] | None:
        with self.lock, self._conn:
            if ok and egress_ip:
                self._conn.execute(
                    """
                    UPDATE nodes
                       SET proxy_ok = 1, egress_ip = ?, latency_ms = ?,
                           last_probe_at = ?
                     WHERE node_id = ?
                    """,
                    (egress_ip, latency_ms, now, node_id),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE nodes
                       SET proxy_ok = ?, latency_ms = ?, last_probe_at = ?
                     WHERE node_id = ?
                    """,
                    (int(ok), latency_ms, now, node_id),
                )
        return self.get_node(node_id)

    def set_node_disabled(
        self,
        node_id: str,
        *,
        disabled: bool,
        reason: str | None,
    ) -> dict[str, Any] | None:
        with self.lock, self._conn:
            self._conn.execute(
                "UPDATE nodes SET disabled = ?, disabled_reason = ? WHERE node_id = ?",
                (int(disabled), reason, node_id),
            )
        return self.get_node(node_id)

    def patch_node(
        self,
        node_id: str,
        *,
        weight: float | None = None,
        max_slots: int | None = None,
        tags: Iterable[str] | None = None,
    ) -> dict[str, Any] | None:
        assignments: list[str] = []
        values: list[Any] = []
        if weight is not None:
            assignments.append("weight = ?")
            values.append(weight)
        if max_slots is not None:
            assignments.append("max_slots = ?")
            values.append(max_slots)
        if tags is not None:
            assignments.append("tags = ?")
            values.append(json.dumps(sorted(set(tags))))
        if not assignments:
            return self.get_node(node_id)
        values.append(node_id)
        with self.lock, self._conn:
            self._conn.execute(
                f"UPDATE nodes SET {', '.join(assignments)} WHERE node_id = ?",
                values,
            )
        return self.get_node(node_id)

    def delete_node(self, node_id: str) -> bool:
        with self.lock, self._conn:
            cursor = self._conn.execute(
                "DELETE FROM nodes WHERE node_id = ?", (node_id,)
            )
            if cursor.rowcount == 0:
                return False
            self._conn.execute("DELETE FROM leases WHERE node_id = ?", (node_id,))
            self._conn.execute(
                "DELETE FROM cooldowns WHERE node_id = ?", (node_id,)
            )
            self._conn.execute(
                "DELETE FROM affinities WHERE node_id = ?", (node_id,)
            )
        return True

    # -------------------------------------------------------------- cooldowns
    def list_cooldowns(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self._conn.execute(
                "SELECT * FROM cooldowns ORDER BY node_id, scope, retailer, country"
            ).fetchall()
        return [cooldown_to_dict(row) for row in rows]

    def list_active_cooldowns(self, now: float) -> list[dict[str, Any]]:
        with self.lock:
            rows = self._conn.execute(
                "SELECT * FROM cooldowns WHERE until > ? ORDER BY node_id, scope",
                (now,),
            ).fetchall()
        return [cooldown_to_dict(row) for row in rows]

    def get_cooldown(
        self, node_id: str, scope: str, retailer: str, country: str
    ) -> dict[str, Any] | None:
        with self.lock:
            row = self._conn.execute(
                """
                SELECT * FROM cooldowns
                 WHERE node_id = ? AND scope = ? AND retailer = ? AND country = ?
                """,
                (node_id, scope, retailer, country),
            ).fetchone()
        return cooldown_to_dict(row) if row else None

    def upsert_cooldown(
        self,
        *,
        node_id: str,
        scope: str,
        retailer: str,
        country: str,
        until: float,
        reason: str | None,
        source: str,
        streak: int,
        now: float,
    ) -> dict[str, Any]:
        with self.lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO cooldowns (
                    node_id, scope, retailer, country, until, reason, source,
                    streak, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(node_id, scope, retailer, country) DO UPDATE SET
                    until = excluded.until,
                    reason = excluded.reason,
                    source = excluded.source,
                    streak = excluded.streak,
                    updated_at = excluded.updated_at
                """,
                (
                    node_id,
                    scope,
                    retailer,
                    country,
                    until,
                    reason,
                    source,
                    streak,
                    now,
                    now,
                ),
            )
        row = self.get_cooldown(node_id, scope, retailer, country)
        assert row is not None
        return row

    def clear_retailer_cooldowns(
        self, node_id: str, retailer: str, country: str
    ) -> int:
        """Clear a retailer cooldown, including a country-agnostic manual row."""

        with self.lock, self._conn:
            cursor = self._conn.execute(
                """
                DELETE FROM cooldowns
                 WHERE node_id = ? AND scope = 'retailer' AND retailer = ?
                   AND (country = ? OR country = '')
                """,
                (node_id, retailer, country),
            )
            return cursor.rowcount

    def clear_cooldowns(
        self,
        node_id: str,
        *,
        scope: str | None = None,
        retailer: str | None = None,
        country: str | None = None,
    ) -> int:
        """Admin clear.

        ``scope='all'`` (or omitted) clears every cooldown for the node.
        ``scope='retailer'`` clears the matching retailer, optionally limited to
        one country.
        """

        clauses = ["node_id = ?"]
        values: list[Any] = [node_id]
        if scope is not None and scope != "all":
            clauses.append("scope = ?")
            values.append(scope)
            if retailer:
                clauses.append("retailer = ?")
                values.append(retailer)
            if country:
                clauses.append("(country = ? OR country = '')")
                values.append(country)
        with self.lock, self._conn:
            cursor = self._conn.execute(
                f"DELETE FROM cooldowns WHERE {' AND '.join(clauses)}", values
            )
            return cursor.rowcount

    # -------------------------------------------------------------- affinities
    def get_affinity(self, affinity_key: str) -> dict[str, Any] | None:
        with self.lock:
            row = self._conn.execute(
                "SELECT * FROM affinities WHERE affinity_key = ?",
                (affinity_key,),
            ).fetchone()
        return dict(row) if row else None

    def upsert_affinity(
        self, affinity_key: str, node_id: str, lease_id: str, now: float
    ) -> None:
        with self.lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO affinities (affinity_key, node_id, lease_id, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(affinity_key) DO UPDATE SET
                    node_id = excluded.node_id,
                    lease_id = excluded.lease_id,
                    updated_at = excluded.updated_at
                """,
                (affinity_key, node_id, lease_id, now),
            )

    def delete_affinity_for_lease(self, lease_id: str) -> int:
        with self.lock, self._conn:
            cursor = self._conn.execute(
                "DELETE FROM affinities WHERE lease_id = ?", (lease_id,)
            )
            return cursor.rowcount

    def delete_affinity(self, affinity_key: str) -> int:
        with self.lock, self._conn:
            cursor = self._conn.execute(
                "DELETE FROM affinities WHERE affinity_key = ?", (affinity_key,)
            )
            return cursor.rowcount

    def list_affinities(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self._conn.execute(
                "SELECT * FROM affinities ORDER BY affinity_key"
            ).fetchall()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------ leases
    def get_lease(self, lease_id: str) -> dict[str, Any] | None:
        with self.lock:
            row = self._conn.execute(
                "SELECT * FROM leases WHERE lease_id = ?", (lease_id,)
            ).fetchone()
        return lease_to_dict(row) if row else None

    def active_slots_by_node(self, now: float) -> dict[str, int]:
        with self.lock:
            rows = self._conn.execute(
                """
                SELECT node_id, COALESCE(SUM(slots), 0) AS slots
                  FROM leases
                 WHERE expires_at > ?
                 GROUP BY node_id
                """,
                (now,),
            ).fetchall()
        return {row["node_id"]: int(row["slots"]) for row in rows}

    def list_active_leases(self, now: float) -> list[dict[str, Any]]:
        with self.lock:
            rows = self._conn.execute(
                """
                SELECT * FROM leases
                 WHERE expires_at > ?
                 ORDER BY created_at DESC
                """,
                (now,),
            ).fetchall()
        return [lease_to_dict(row) for row in rows]

    def create_lease(
        self,
        *,
        lease_id: str,
        client_id: str,
        retailer: str,
        country: str,
        task_id: str,
        slots: int,
        node_id: str,
        affinity_key: str | None,
        required_tags: Iterable[str],
        created_at: float,
        expires_at: float,
    ) -> dict[str, Any]:
        with self.lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO leases (
                    lease_id, client_id, retailer, country, task_id, slots,
                    node_id, affinity_key, required_tags, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lease_id,
                    client_id,
                    retailer,
                    country,
                    task_id,
                    slots,
                    node_id,
                    affinity_key,
                    json.dumps(sorted(set(required_tags))),
                    created_at,
                    expires_at,
                ),
            )
        return self.get_lease(lease_id)  # type: ignore[return-value]

    def extend_lease(self, lease_id: str, *, expires_at: float) -> dict[str, Any] | None:
        with self.lock, self._conn:
            self._conn.execute(
                "UPDATE leases SET expires_at = ? WHERE lease_id = ?",
                (expires_at, lease_id),
            )
        return self.get_lease(lease_id)

    def release_lease(self, lease_id: str) -> dict[str, Any] | None:
        """Delete a lease and its affinity atomically.

        Returns the released lease, or ``None`` when the lease does not exist.
        """

        with self.lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM leases WHERE lease_id = ?", (lease_id,)
            ).fetchone()
            self._conn.execute(
                "DELETE FROM affinities WHERE lease_id = ?", (lease_id,)
            )
            if row is None:
                return None
            self._conn.execute(
                "DELETE FROM leases WHERE lease_id = ?", (lease_id,)
            )
            lease = lease_to_dict(row)
        return lease

    def delete_expired_leases(self, now: float) -> int:
        """Delete expired leases and their affinities, recording lease events."""

        with self.lock, self._conn:
            rows = self._conn.execute(
                "SELECT * FROM leases WHERE expires_at <= ?", (now,)
            ).fetchall()
            if not rows:
                return 0
            self._conn.execute(
                """
                DELETE FROM affinities
                 WHERE lease_id IN (
                    SELECT lease_id FROM leases WHERE expires_at <= ?
                 )
                """,
                (now,),
            )
            self._conn.execute(
                "DELETE FROM leases WHERE expires_at <= ?", (now,)
            )
            expired = [lease_to_dict(row) for row in rows]

        for lease in expired:
            self.add_event(
                "lease",
                ts=now,
                node_id=lease["node_id"],
                retailer=lease["retailer"],
                country=lease["country"],
                outcome="expire",
                detail=(
                    f"task_id={lease['task_id']} slots={lease['slots']} "
                    f"affinity_key={lease['affinity_key']}"
                ),
            )
        return len(expired)

    # ------------------------------------------------------------------ events
    def add_event(
        self,
        kind: str,
        *,
        ts: float | None = None,
        node_id: str | None = None,
        retailer: str | None = None,
        country: str | None = None,
        outcome: str | None = None,
        http_status: int | None = None,
        detail: str | None = None,
        actor: str | None = None,
    ) -> int:
        with self.lock, self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO events (
                    ts, kind, node_id, retailer, country, outcome,
                    http_status, detail, actor
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    utcnow() if ts is None else ts,
                    kind,
                    node_id,
                    retailer,
                    country,
                    outcome,
                    http_status,
                    detail,
                    actor,
                ),
            )
            return int(cursor.lastrowid or 0)

    def list_events(
        self, *, limit: int = 50, before: int | None = None
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self.lock:
            if before is None:
                rows = self._conn.execute(
                    "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM events WHERE id < ? ORDER BY id DESC LIMIT ?",
                    (before, limit),
                ).fetchall()
        return [event_to_dict(row) for row in rows]

    def events_between(
        self, start: float, end: float, *, kinds: Iterable[str] | None = None
    ) -> list[dict[str, Any]]:
        clauses = ["ts >= ?", "ts <= ?"]
        values: list[Any] = [start, end]
        if kinds:
            placeholders = ", ".join("?" for _ in kinds)
            clauses.append(f"kind IN ({placeholders})")
            values.extend(kinds)
        with self.lock:
            rows = self._conn.execute(
                f"SELECT * FROM events WHERE {' AND '.join(clauses)} ORDER BY ts",
                values,
            ).fetchall()
        return [event_to_dict(row) for row in rows]

    def count_events(
        self,
        *,
        kind: str | None = None,
        outcome: str | None = None,
        since: float | None = None,
        until: float | None = None,
    ) -> int:
        clauses: list[str] = []
        values: list[Any] = []
        if kind:
            clauses.append("kind = ?")
            values.append(kind)
        if outcome:
            clauses.append("outcome = ?")
            values.append(outcome)
        if since is not None:
            clauses.append("ts >= ?")
            values.append(since)
        if until is not None:
            clauses.append("ts <= ?")
            values.append(until)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.lock:
            row = self._conn.execute(
                f"SELECT COUNT(*) AS n FROM events {where}", values
            ).fetchone()
        return int(row["n"])

    def prune_events(self, cutoff_ts: float) -> int:
        with self.lock, self._conn:
            cursor = self._conn.execute(
                "DELETE FROM events WHERE ts < ?", (cutoff_ts,)
            )
            return cursor.rowcount

    def timeseries(
        self, *, hours: int, bucket_s: int, now: float
    ) -> list[dict[str, Any]]:
        """Aggregate lease/report events into zero-filled aligned buckets.

        The current partial bucket is included, so ``hours=24&bucket=1h``
        returns exactly 24 hourly buckets.
        """

        count = max(1, math.ceil(hours * 3600 / bucket_s))
        last = int(now // bucket_s) * bucket_s
        first = last - (count - 1) * bucket_s
        buckets: dict[int, dict[str, Any]] = {}
        for index in range(count):
            bucket = first + index * bucket_s
            buckets[bucket] = {
                "start": iso_utc(bucket),
                "lease_count": 0,
                "report_count": 0,
                "success": 0,
                "blocked": 0,
                "rate_limited": 0,
                "transport_error": 0,
                "empty": 0,
            }

        events = self.events_between(first, now, kinds=("lease", "report"))
        for event in events:
            key = int(event["ts"] // bucket_s) * bucket_s
            entry = buckets.get(key)
            if entry is None:
                continue
            if event["kind"] == "lease":
                entry["lease_count"] += 1
                continue
            entry["report_count"] += 1
            outcome = event["outcome"]
            if outcome in entry:
                entry[outcome] += 1
        return [buckets[key] for key in sorted(buckets)]
