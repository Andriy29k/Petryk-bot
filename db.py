"""SQLite storage for the assistant bot."""
import sqlite3
from datetime import datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS meters (
    id      INTEGER PRIMARY KEY,
    name    TEXT NOT NULL UNIQUE,
    unit    TEXT NOT NULL,
    tariff  REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS readings (
    id        INTEGER PRIMARY KEY,
    meter_id  INTEGER NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
    value     REAL NOT NULL,
    taken_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_readings_meter ON readings(meter_id, taken_at);
"""

DEFAULT_METERS = [
    ("Світло", "кВт·год", 4.32),
    ("Холодна вода", "м³", 0),
    ("Гаряча вода", "м³", 0),
]


class DB:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        if not self.conn.execute("SELECT 1 FROM meters LIMIT 1").fetchone():
            self.conn.executemany(
                "INSERT INTO meters(name, unit, tariff) VALUES (?, ?, ?)", DEFAULT_METERS
            )
        self.conn.commit()

    # --- meters ---
    def meters(self):
        return self.conn.execute("SELECT * FROM meters ORDER BY id").fetchall()

    def meter(self, meter_id: int):
        return self.conn.execute("SELECT * FROM meters WHERE id = ?", (meter_id,)).fetchone()

    def add_meter(self, name: str, unit: str, tariff: float = 0):
        self.conn.execute(
            "INSERT INTO meters(name, unit, tariff) VALUES (?, ?, ?)", (name, unit, tariff)
        )
        self.conn.commit()

    def delete_meter(self, meter_id: int):
        self.conn.execute("DELETE FROM meters WHERE id = ?", (meter_id,))
        self.conn.commit()

    def set_tariff(self, meter_id: int, tariff: float):
        self.conn.execute("UPDATE meters SET tariff = ? WHERE id = ?", (tariff, meter_id))
        self.conn.commit()

    # --- readings ---
    def last_reading(self, meter_id: int):
        return self.conn.execute(
            "SELECT * FROM readings WHERE meter_id = ? ORDER BY taken_at DESC, id DESC LIMIT 1",
            (meter_id,),
        ).fetchone()

    def add_reading(self, meter_id: int, value: float, taken_at: datetime | None = None):
        ts = (taken_at or datetime.now()).isoformat(timespec="seconds")
        self.conn.execute(
            "INSERT INTO readings(meter_id, value, taken_at) VALUES (?, ?, ?)",
            (meter_id, value, ts),
        )
        self.conn.commit()

    def undo_last(self, meter_id: int) -> bool:
        row = self.last_reading(meter_id)
        if not row:
            return False
        self.conn.execute("DELETE FROM readings WHERE id = ?", (row["id"],))
        self.conn.commit()
        return True

    def history(self, meter_id: int, limit: int = 12):
        rows = self.conn.execute(
            "SELECT * FROM readings WHERE meter_id = ? ORDER BY taken_at DESC, id DESC LIMIT ?",
            (meter_id, limit + 1),
        ).fetchall()
        # returns list of (reading, consumption since previous or None), newest first
        out = []
        for i, r in enumerate(rows[:limit]):
            prev = rows[i + 1] if i + 1 < len(rows) else None
            out.append((r, r["value"] - prev["value"] if prev else None))
        return out
