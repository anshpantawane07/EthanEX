"""
Tiny SQLite layer for crowd-sourced pump reports (Python standard library only).

One table, `reports`. A report says: "at station X, blend Y is (not) available, price Z".
The database file is created automatically on first start.
"""

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    station_id    TEXT    NOT NULL,
    blend         TEXT    NOT NULL,
    available     INTEGER NOT NULL,
    price_per_litre REAL,
    client_id     TEXT,
    created_at    TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reports_station ON reports(station_id, created_at);
"""


def _connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(path: str) -> None:
    with closing(_connect(path)) as conn:
        conn.executescript(SCHEMA)
        conn.commit()


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def recent_duplicate(path: str, station_id: str, blend: str, client_id: Optional[str], minutes: int = 10) -> bool:
    """True if this client already reported this blend at this station in the last N minutes."""
    if not client_id:
        return False
    since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    with closing(_connect(path)) as conn:
        row = conn.execute(
            "SELECT 1 FROM reports WHERE station_id=? AND blend=? AND client_id=? AND created_at>=? LIMIT 1",
            (station_id, blend, client_id, since)).fetchone()
    return row is not None


def add_report(path: str, station_id: str, blend: str, available: bool,
               price_per_litre: Optional[float], client_id: Optional[str]) -> dict:
    created = _now_iso()
    with closing(_connect(path)) as conn:
        cur = conn.execute(
            "INSERT INTO reports (station_id, blend, available, price_per_litre, client_id, created_at) "
            "VALUES (?,?,?,?,?,?)",
            (station_id, blend, int(available), price_per_litre, client_id, created))
        conn.commit()
        new_id = cur.lastrowid
    return {"id": new_id, "station_id": station_id, "blend": blend, "available": available,
            "price_per_litre": price_per_litre, "created_at": created}


def list_reports(path: str, station_id: Optional[str] = None, limit: int = 500,
                 with_client: bool = False) -> list:
    """Return reports newest-first. `with_client=True` is for internal scoring only."""
    sql, args = "SELECT * FROM reports", []
    if station_id:
        sql += " WHERE station_id=?"
        args.append(station_id)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
    args.append(limit)
    with closing(_connect(path)) as conn:
        rows = conn.execute(sql, args).fetchall()
    out = []
    for r in rows:
        item = {"id": r["id"], "station_id": r["station_id"], "blend": r["blend"],
                "available": bool(r["available"]), "price_per_litre": r["price_per_litre"],
                "created_at": r["created_at"]}
        if with_client:
            item["client_id"] = r["client_id"]
        out.append(item)
    return out   # client_id is never returned unless explicitly requested internally


def count_reports(path: str) -> int:
    with closing(_connect(path)) as conn:
        return conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
