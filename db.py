"""SQLite storage for the assistant bot.

All user data belongs to a household: members of one household share meters,
the shopping list and duties, and never see other households' data.
"""
import sqlite3

SCHEMA_VERSION = 5

SCHEMA = """
CREATE TABLE IF NOT EXISTS households (
    id    INTEGER PRIMARY KEY,
    name  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    tg_id         INTEGER PRIMARY KEY,
    household_id  INTEGER NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    is_admin      INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS invites (
    code          TEXT PRIMARY KEY,
    household_id  INTEGER REFERENCES households(id) ON DELETE CASCADE,  -- NULL = new household
    created_by    INTEGER NOT NULL,
    expires_at    TEXT NOT NULL,
    used_by       INTEGER
);
CREATE TABLE IF NOT EXISTS meters (
    id            INTEGER PRIMARY KEY,
    household_id  INTEGER NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL CHECK (kind IN ('electric', 'water')),
    water_type    TEXT CHECK (water_type IN ('cold', 'hot')),
    label         TEXT NOT NULL,
    zones         INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS tariffs (
    household_id  INTEGER NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    key           TEXT NOT NULL,
    price         REAL NOT NULL,
    PRIMARY KEY (household_id, key)
);
CREATE TABLE IF NOT EXISTS readings (
    id        INTEGER PRIMARY KEY,
    meter_id  INTEGER NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
    zone      INTEGER NOT NULL DEFAULT 0,
    value     REAL NOT NULL,
    taken_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_readings_meter ON readings(meter_id, taken_at);
CREATE TABLE IF NOT EXISTS shopping_items (
    id            INTEGER PRIMARY KEY,
    household_id  INTEGER NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    text          TEXT NOT NULL,
    added_by      INTEGER NOT NULL,
    done          INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    done_at       TEXT
);
CREATE TABLE IF NOT EXISTS duties (
    id              INTEGER PRIMARY KEY,
    household_id    INTEGER NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    start_at        TEXT NOT NULL,
    end_at          TEXT NOT NULL,
    created_by      INTEGER NOT NULL,
    start_notified  INTEGER NOT NULL DEFAULT 0,
    end_notified    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS todos (
    id            INTEGER PRIMARY KEY,
    household_id  INTEGER NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    owner_id      INTEGER,          -- personal task of this user; NULL = shared with the household
    text          TEXT NOT NULL,
    due_at        TEXT,             -- 'YYYY-MM-DD' (date only) or 'YYYY-MM-DDTHH:MM:SS'; NULL = no due
    remind_at     TEXT,             -- next reminder; NULL = none pending
    created_by    INTEGER NOT NULL,
    created_at    TEXT NOT NULL,
    done          INTEGER NOT NULL DEFAULT 0,
    done_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_todos_household ON todos(household_id);
CREATE TABLE IF NOT EXISTS household_settings (
    household_id  INTEGER NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    key           TEXT NOT NULL,
    value         TEXT NOT NULL,
    PRIMARY KEY (household_id, key)
);
CREATE TABLE IF NOT EXISTS birthdays (
    id            INTEGER PRIMARY KEY,
    household_id  INTEGER NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    month         INTEGER NOT NULL,
    day           INTEGER NOT NULL,
    year          INTEGER,          -- NULL = unknown (no age shown)
    created_by    INTEGER NOT NULL,
    created_at    TEXT NOT NULL,
    morning_sent  TEXT,             -- YYYY-MM-DD of the last morning / evening reminder
    evening_sent  TEXT
);
CREATE INDEX IF NOT EXISTS idx_birthdays_date ON birthdays(month, day);
"""


class DB:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._migrate()

    def _migrate(self):
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version < 2:
            # v1 had single-user meters/readings with test data only: start from scratch.
            self.conn.executescript("DROP TABLE IF EXISTS readings; DROP TABLE IF EXISTS meters;")
        self.conn.executescript(SCHEMA)
        self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self.conn.commit()

    # --- households & users ---
    def add_household(self, name: str) -> int:
        cur = self.conn.execute("INSERT INTO households(name) VALUES (?)", (name,))
        self.conn.commit()
        return cur.lastrowid

    def household(self, household_id: int):
        return self.conn.execute("SELECT * FROM households WHERE id = ?", (household_id,)).fetchone()

    def user(self, tg_id: int):
        return self.conn.execute("SELECT * FROM users WHERE tg_id = ?", (tg_id,)).fetchone()

    def add_user(self, tg_id: int, household_id: int, name: str, is_admin: bool = False):
        self.conn.execute(
            "INSERT INTO users(tg_id, household_id, name, is_admin) VALUES (?, ?, ?, ?)",
            (tg_id, household_id, name, int(is_admin)),
        )
        self.conn.commit()

    def rename_user(self, tg_id: int, name: str):
        self.conn.execute("UPDATE users SET name = ? WHERE tg_id = ?", (name, tg_id))
        self.conn.commit()

    def members(self, household_id: int):
        return self.conn.execute(
            "SELECT * FROM users WHERE household_id = ? ORDER BY is_admin DESC, name",
            (household_id,),
        ).fetchall()

    def households(self):
        return self.conn.execute("SELECT * FROM households ORDER BY id").fetchall()

    def all_users(self):
        """Every user with their household name, grouped by household."""
        return self.conn.execute(
            "SELECT u.*, h.name AS household_name FROM users u JOIN households h ON h.id = u.household_id "
            "ORDER BY h.id, u.is_admin DESC, u.name"
        ).fetchall()

    def delete_user(self, tg_id: int) -> bool:
        """Remove a user and their unused invites. A household left without members is removed
        together with all its data. Returns True if the household was removed."""
        user = self.user(tg_id)
        if not user:
            return False
        hid = user["household_id"]
        with self.conn:
            self.conn.execute("DELETE FROM users WHERE tg_id = ?", (tg_id,))
            self.conn.execute("DELETE FROM invites WHERE created_by = ? AND used_by IS NULL", (tg_id,))
            self.conn.execute("DELETE FROM todos WHERE owner_id = ?", (tg_id,))
            left = self.conn.execute("SELECT COUNT(*) FROM users WHERE household_id = ?", (hid,)).fetchone()[0]
            if left == 0:
                self.conn.execute("DELETE FROM households WHERE id = ?", (hid,))
        return left == 0

    # --- meters ---
    def add_meter(self, household_id: int, kind: str, label: str, zones: int = 1,
                  water_type: str | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO meters(household_id, kind, water_type, label, zones) VALUES (?, ?, ?, ?, ?)",
            (household_id, kind, water_type, label, zones),
        )
        self.conn.commit()
        return cur.lastrowid

    def meter(self, meter_id: int):
        return self.conn.execute("SELECT * FROM meters WHERE id = ?", (meter_id,)).fetchone()

    def meters(self, household_id: int, kind: str):
        return self.conn.execute(
            "SELECT * FROM meters WHERE household_id = ? AND kind = ? ORDER BY water_type, label, id",
            (household_id, kind),
        ).fetchall()

    def households_with_meters(self) -> dict[int, set[str]]:
        """{household_id: {meter kinds}} for households that have any meters."""
        out: dict[int, set[str]] = {}
        for r in self.conn.execute("SELECT DISTINCT household_id, kind FROM meters"):
            out.setdefault(r["household_id"], set()).add(r["kind"])
        return out

    def set_zones(self, meter_id: int, zones: int):
        self.conn.execute("UPDATE meters SET zones = ? WHERE id = ?", (zones, meter_id))
        self.conn.commit()

    def rename_meter(self, meter_id: int, label: str):
        self.conn.execute("UPDATE meters SET label = ? WHERE id = ?", (label, meter_id))
        self.conn.commit()

    def delete_meter(self, meter_id: int):
        self.conn.execute("DELETE FROM meters WHERE id = ?", (meter_id,))
        self.conn.commit()

    # --- readings: one record = one row per zone sharing the same taken_at ---
    def add_record(self, meter_id: int, values: dict[int, float], taken_at: str):
        with self.conn:
            self.conn.executemany(
                "INSERT INTO readings(meter_id, zone, value, taken_at) VALUES (?, ?, ?, ?)",
                [(meter_id, zone, value, taken_at) for zone, value in sorted(values.items())],
            )

    def records(self, meter_id: int, limit: int | None = None) -> list[dict]:
        """Records newest first: {"taken_at", "values": {zone: value}, "id": a reading id}."""
        rows = self.conn.execute(
            "SELECT * FROM readings WHERE meter_id = ? ORDER BY taken_at DESC, zone",
            (meter_id,),
        ).fetchall()
        out: list[dict] = []
        for r in rows:
            if not out or out[-1]["taken_at"] != r["taken_at"]:
                if limit is not None and len(out) == limit:
                    break
                out.append({"taken_at": r["taken_at"], "values": {}, "id": r["id"]})
            out[-1]["values"][r["zone"]] = r["value"]
        return out

    def last_record(self, meter_id: int) -> dict | None:
        recs = self.records(meter_id, limit=1)
        return recs[0] if recs else None

    def reading(self, reading_id: int):
        return self.conn.execute("SELECT * FROM readings WHERE id = ?", (reading_id,)).fetchone()

    def delete_record(self, meter_id: int, taken_at: str):
        self.conn.execute(
            "DELETE FROM readings WHERE meter_id = ? AND taken_at = ?", (meter_id, taken_at)
        )
        self.conn.commit()

    # --- tariffs (keys: el_single, el_day, el_night, water_cold, water_hot) ---
    def tariffs(self, household_id: int) -> dict[str, float]:
        rows = self.conn.execute(
            "SELECT key, price FROM tariffs WHERE household_id = ?", (household_id,)
        ).fetchall()
        return {r["key"]: r["price"] for r in rows}

    def set_tariff(self, household_id: int, key: str, price: float):
        self.conn.execute(
            "INSERT INTO tariffs(household_id, key, price) VALUES (?, ?, ?) "
            "ON CONFLICT(household_id, key) DO UPDATE SET price = excluded.price",
            (household_id, key, price),
        )
        self.conn.commit()

    # --- shopping list ---
    def shopping_items(self, household_id: int):
        """Items to buy first (in order added), then bought ones."""
        return self.conn.execute(
            "SELECT * FROM shopping_items WHERE household_id = ? ORDER BY done, id",
            (household_id,),
        ).fetchall()

    def add_shopping_items(self, household_id: int, texts: list[str], added_by: int, now: str):
        with self.conn:
            self.conn.executemany(
                "INSERT INTO shopping_items(household_id, text, added_by, created_at) VALUES (?, ?, ?, ?)",
                [(household_id, t, added_by, now) for t in texts],
            )

    def toggle_shopping_item(self, household_id: int, item_id: int, now: str) -> bool:
        cur = self.conn.execute(
            "UPDATE shopping_items SET done = 1 - done, "
            "done_at = CASE WHEN done = 0 THEN ? ELSE NULL END "
            "WHERE id = ? AND household_id = ?",
            (now, item_id, household_id),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def clear_done_shopping(self, household_id: int) -> int:
        cur = self.conn.execute(
            "DELETE FROM shopping_items WHERE household_id = ? AND done = 1", (household_id,)
        )
        self.conn.commit()
        return cur.rowcount

    # --- duties ---
    def add_duty(self, household_id: int, start_at: str, end_at: str, created_by: int) -> int:
        cur = self.conn.execute(
            "INSERT INTO duties(household_id, start_at, end_at, created_by) VALUES (?, ?, ?, ?)",
            (household_id, start_at, end_at, created_by),
        )
        self.conn.commit()
        return cur.lastrowid

    def duty(self, duty_id: int):
        return self.conn.execute("SELECT * FROM duties WHERE id = ?", (duty_id,)).fetchone()

    def duties(self, household_id: int, ending_after: str):
        """Current and future duties (end later than the given time), soonest first."""
        return self.conn.execute(
            "SELECT * FROM duties WHERE household_id = ? AND end_at > ? ORDER BY start_at",
            (household_id, ending_after),
        ).fetchall()

    def overlapping_duty(self, household_id: int, start_at: str, end_at: str):
        return self.conn.execute(
            "SELECT * FROM duties WHERE household_id = ? AND start_at < ? AND end_at > ?",
            (household_id, end_at, start_at),
        ).fetchone()

    def delete_duty(self, duty_id: int):
        self.conn.execute("DELETE FROM duties WHERE id = ?", (duty_id,))
        self.conn.commit()

    def duties_with_pending_reminders(self, until: str):
        """Duties whose start or end (not yet notified) is at or before `until`."""
        return self.conn.execute(
            "SELECT * FROM duties WHERE (start_notified = 0 AND start_at <= ?) "
            "OR (end_notified = 0 AND end_at <= ?)",
            (until, until),
        ).fetchall()

    def mark_duty_notified(self, duty_id: int, which: str):
        column = {"start": "start_notified", "end": "end_notified"}[which]
        self.conn.execute(f"UPDATE duties SET {column} = 1 WHERE id = ?", (duty_id,))
        self.conn.commit()

    # --- household settings (key/value) ---
    def setting(self, household_id: int, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute(
            "SELECT value FROM household_settings WHERE household_id = ? AND key = ?", (household_id, key)
        ).fetchone()
        return row["value"] if row else default

    def set_setting(self, household_id: int, key: str, value: str | None):
        """Store a setting; None removes it."""
        if value is None:
            self.conn.execute("DELETE FROM household_settings WHERE household_id = ? AND key = ?",
                              (household_id, key))
        else:
            self.conn.execute(
                "INSERT INTO household_settings(household_id, key, value) VALUES (?, ?, ?) "
                "ON CONFLICT(household_id, key) DO UPDATE SET value = excluded.value",
                (household_id, key, str(value)),
            )
        self.conn.commit()

    def households_with_setting(self, key: str) -> list[int]:
        return [r["household_id"] for r in self.conn.execute(
            "SELECT household_id FROM household_settings WHERE key = ? ORDER BY household_id", (key,))]

    # --- birthdays ---
    BIRTHDAY_FIELDS = {"name", "month", "day", "year", "morning_sent", "evening_sent"}

    def add_birthday(self, household_id: int, name: str, month: int, day: int, year: int | None,
                     created_by: int, now: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO birthdays(household_id, name, month, day, year, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (household_id, name, month, day, year, created_by, now),
        )
        self.conn.commit()
        return cur.lastrowid

    def birthday(self, birthday_id: int, household_id: int):
        return self.conn.execute(
            "SELECT * FROM birthdays WHERE id = ? AND household_id = ?", (birthday_id, household_id)
        ).fetchone()

    def birthdays(self, household_id: int):
        return self.conn.execute(
            "SELECT * FROM birthdays WHERE household_id = ? ORDER BY month, day, name", (household_id,)
        ).fetchall()

    def birthdays_on(self, month: int, days: list[int]):
        """Birthdays of all households on these days of the month."""
        marks = ",".join("?" * len(days))
        return self.conn.execute(
            f"SELECT * FROM birthdays WHERE month = ? AND day IN ({marks}) ORDER BY household_id, name",
            (month, *days),
        ).fetchall()

    def update_birthday(self, birthday_id: int, **fields):
        assert fields and set(fields) <= self.BIRTHDAY_FIELDS, fields
        sets = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE birthdays SET {sets} WHERE id = ?", (*fields.values(), birthday_id))
        self.conn.commit()

    def delete_birthday(self, birthday_id: int):
        self.conn.execute("DELETE FROM birthdays WHERE id = ?", (birthday_id,))
        self.conn.commit()

    # --- todos ---
    # A user sees the shared tasks of their household and their own personal ones.
    _VISIBLE = "household_id = ? AND (owner_id IS NULL OR owner_id = ?)"
    TODO_FIELDS = {"text", "due_at", "remind_at", "owner_id", "done", "done_at"}

    def todos(self, household_id: int, tg_id: int):
        """Open tasks by due (no due last), then done ones."""
        return self.conn.execute(
            f"SELECT * FROM todos WHERE {self._VISIBLE} "
            "ORDER BY done, due_at IS NULL, due_at, id",
            (household_id, tg_id),
        ).fetchall()

    def todo(self, todo_id: int, household_id: int, tg_id: int):
        """The task if this user may see it, else None."""
        return self.conn.execute(
            f"SELECT * FROM todos WHERE id = ? AND {self._VISIBLE}", (todo_id, household_id, tg_id)
        ).fetchone()

    def add_todo(self, household_id: int, owner_id: int | None, text: str, created_by: int, now: str,
                 due_at: str | None = None, remind_at: str | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO todos(household_id, owner_id, text, due_at, remind_at, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (household_id, owner_id, text, due_at, remind_at, created_by, now),
        )
        self.conn.commit()
        return cur.lastrowid

    def update_todo(self, todo_id: int, **fields):
        assert fields and set(fields) <= self.TODO_FIELDS, fields
        sets = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE todos SET {sets} WHERE id = ?", (*fields.values(), todo_id))
        self.conn.commit()

    def delete_todo(self, todo_id: int):
        self.conn.execute("DELETE FROM todos WHERE id = ?", (todo_id,))
        self.conn.commit()

    def clear_done_todos(self, household_id: int, tg_id: int) -> int:
        cur = self.conn.execute(f"DELETE FROM todos WHERE done = 1 AND {self._VISIBLE}", (household_id, tg_id))
        self.conn.commit()
        return cur.rowcount

    def todos_to_remind(self, until: str):
        return self.conn.execute(
            "SELECT * FROM todos WHERE done = 0 AND remind_at IS NOT NULL AND remind_at <= ? ORDER BY remind_at",
            (until,),
        ).fetchall()

    # --- invites ---
    def add_invite(self, code: str, household_id: int | None, created_by: int, expires_at: str):
        self.conn.execute(
            "INSERT INTO invites(code, household_id, created_by, expires_at) VALUES (?, ?, ?, ?)",
            (code, household_id, created_by, expires_at),
        )
        self.conn.commit()

    def invite(self, code: str):
        return self.conn.execute("SELECT * FROM invites WHERE code = ?", (code,)).fetchone()

    def use_invite(self, code: str, tg_id: int, name: str, now: str):
        """Join the household of a valid invite (creating it if needed). Returns household id or None."""
        inv = self.invite(code)
        if not inv or inv["used_by"] is not None or inv["expires_at"] < now or self.user(tg_id):
            return None
        with self.conn:
            household_id = inv["household_id"]
            if household_id is None:
                household_id = self.conn.execute(
                    "INSERT INTO households(name) VALUES (?)", (f"Дім {name}",)
                ).lastrowid
            self.conn.execute(
                "INSERT INTO users(tg_id, household_id, name) VALUES (?, ?, ?)",
                (tg_id, household_id, name),
            )
            self.conn.execute("UPDATE invites SET used_by = ? WHERE code = ?", (tg_id, code))
        return household_id
