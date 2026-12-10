"""SQLite store that makes daily re-runs safe.

Every proposal has a stable key (hash of its type, target and proposed values).
Once a key is approved, applied or rejected it is never proposed again.
"""
import json
import sqlite3
from datetime import datetime, timezone

DB_FILE = "state.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS proposals (
    key          TEXT PRIMARY KEY,
    type         TEXT NOT NULL,
    account_id   TEXT,
    location     TEXT,
    title        TEXT,
    payload      TEXT,      -- JSON: the exact API changes to make
    evidence     TEXT,      -- JSON: why we think so
    depends_on   TEXT,      -- key of a proposal that must be applied first
    status       TEXT NOT NULL DEFAULT 'pending',  -- pending/applied/rejected/failed
    result       TEXT,      -- JSON: API response or error
    first_seen   TEXT,
    decided_at   TEXT,
    decided_by   TEXT
);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def upsert_pending(conn, p):
    """Insert a new proposal. Returns False if this key was seen before (decided or pending)."""
    if conn.execute("SELECT 1 FROM proposals WHERE key=?", (p["key"],)).fetchone():
        return False
    conn.execute(
        "INSERT INTO proposals (key,type,account_id,location,title,payload,evidence,depends_on,status,first_seen)"
        " VALUES (?,?,?,?,?,?,?,?, 'pending', ?)",
        (p["key"], p["type"], p.get("account_id"), p.get("location"), p["title"],
         json.dumps(p["payload"]), json.dumps(p["evidence"]), p.get("depends_on"), now()))
    return True


def decide(conn, key, status, result=None, by="reviewer"):
    conn.execute("UPDATE proposals SET status=?, result=?, decided_at=?, decided_by=? WHERE key=?",
                 (status, json.dumps(result) if result is not None else None, now(), by, key))
    conn.commit()


def get(conn, key):
    return conn.execute("SELECT * FROM proposals WHERE key=?", (key,)).fetchone()


def all_rows(conn, status=None):
    if status:
        return conn.execute("SELECT * FROM proposals WHERE status=? ORDER BY type, title", (status,)).fetchall()
    return conn.execute("SELECT * FROM proposals ORDER BY status, type, title").fetchall()
