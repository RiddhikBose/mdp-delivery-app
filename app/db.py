"""SQLite storage: deliveries + an append-only event (audit) log."""
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS deliveries (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    destination   TEXT NOT NULL,
    requested_by  TEXT NOT NULL,
    note          TEXT,
    pin           TEXT NOT NULL,
    outcome       TEXT,            -- delivered / not_collected / failed / aborted
    created_at    TEXT NOT NULL,
    created_epoch REAL NOT NULL,
    completed_at  TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id INTEGER,
    ts          TEXT NOT NULL,
    ts_epoch    REAL NOT NULL,
    from_state  TEXT NOT NULL,
    to_state    TEXT NOT NULL,
    trigger     TEXT NOT NULL,
    details     TEXT
);
"""


def _now() -> tuple[str, float]:
    t = time.time()
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds"), t


class Database:
    def __init__(self, path: str = "data/mdp.db") -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def create_delivery(self, destination: str, requested_by: str, note: str, pin: str) -> int:
        ts, ep = _now()
        cur = self.conn.execute(
            "INSERT INTO deliveries (destination, requested_by, note, pin, created_at, created_epoch)"
            " VALUES (?,?,?,?,?,?)", (destination, requested_by, note, pin, ts, ep))
        self.conn.commit()
        return cur.lastrowid

    def finish_delivery(self, delivery_id: int, outcome: str) -> None:
        ts, _ = _now()
        self.conn.execute("UPDATE deliveries SET outcome=?, completed_at=? WHERE id=?",
                          (outcome, ts, delivery_id))
        self.conn.commit()

    def get_delivery(self, delivery_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM deliveries WHERE id=?", (delivery_id,)).fetchone()
        return dict(row) if row else None

    def list_deliveries(self, limit: int = 50) -> list[dict]:
        rows = self.conn.execute(
            "SELECT id, destination, requested_by, note, outcome, created_at, completed_at"
            " FROM deliveries ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def log_event(self, delivery_id, from_state: str, to_state: str, trigger: str,
                  details: str | None = None) -> dict:
        ts, ep = _now()
        cur = self.conn.execute(
            "INSERT INTO events (delivery_id, ts, ts_epoch, from_state, to_state, trigger, details)"
            " VALUES (?,?,?,?,?,?,?)", (delivery_id, ts, ep, from_state, to_state, trigger, details))
        self.conn.commit()
        return {"id": cur.lastrowid, "delivery_id": delivery_id, "ts": ts, "from_state": from_state,
                "to_state": to_state, "trigger": trigger, "details": details}

    def list_events(self, delivery_id: int | None = None, limit: int = 200) -> list[dict]:
        q = "SELECT id, delivery_id, ts, from_state, to_state, trigger, details FROM events"
        args: tuple = ()
        if delivery_id is not None:
            q += " WHERE delivery_id=?"
            args = (delivery_id,)
        q += " ORDER BY id DESC LIMIT ?"
        rows = self.conn.execute(q, args + (limit,)).fetchall()
        return [dict(r) for r in rows][::-1]

    def stats(self) -> dict:
        """Numbers for the Results slide."""
        c = self.conn
        by_outcome = {r["outcome"]: r["n"] for r in c.execute(
            "SELECT outcome, COUNT(*) n FROM deliveries WHERE outcome IS NOT NULL GROUP BY outcome")}
        finished = sum(by_outcome.values())
        delivered = by_outcome.get("delivered", 0)
        # delivery time = dispatch -> arrival, for successful deliveries
        times = [r["t"] for r in c.execute("""
            SELECT a.ts_epoch - d.ts_epoch AS t
            FROM events d JOIN events a ON a.delivery_id = d.delivery_id
            JOIN deliveries x ON x.id = d.delivery_id
            WHERE d.trigger='dispatch' AND a.trigger='nav_succeeded' AND x.outcome='delivered'""")]
        safety_stops = c.execute("SELECT COUNT(*) FROM events WHERE trigger='safety_stop'").fetchone()[0]
        return {
            "finished": finished,
            "by_outcome": by_outcome,
            "success_rate": round(100 * delivered / finished, 1) if finished else None,
            "avg_delivery_time_s": round(sum(times) / len(times), 1) if times else None,
            "safety_stops": safety_stops,
        }
