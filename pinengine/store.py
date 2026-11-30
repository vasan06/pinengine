import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from .config import Settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL, revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pins (
    id TEXT PRIMARY KEY, day TEXT NOT NULL, created TEXT NOT NULL, category TEXT NOT NULL,
    title TEXT NOT NULL, description TEXT NOT NULL, keywords TEXT NOT NULL, alt TEXT NOT NULL,
    concept TEXT NOT NULL, image_hash TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
    board TEXT, board_hint TEXT, source TEXT NOT NULL, provenance TEXT NOT NULL,
    native_width INTEGER NOT NULL, native_height INTEGER NOT NULL, variant TEXT NOT NULL,
    approved TEXT, external_id TEXT UNIQUE, sent TEXT, published_day TEXT,
    simulated TEXT, retry_at TEXT, claimed TEXT, attempt_day TEXT, replacement TEXT UNIQUE REFERENCES pins(id)
);
CREATE INDEX IF NOT EXISTS pin_states ON pins(state, retry_at);
CREATE INDEX IF NOT EXISTS pin_days ON pins(day);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, at TEXT NOT NULL, level TEXT NOT NULL, message TEXT NOT NULL, pin TEXT
);
CREATE TABLE IF NOT EXISTS spending (day TEXT PRIMARY KEY, microusd INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS slots (slot TEXT PRIMARY KEY, completed TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS publication_control (id INTEGER PRIMARY KEY CHECK(id=1), retry_at TEXT NOT NULL);
"""


class Conflict(ValueError):
    pass


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.images = self.root / "artwork"
        self.images.mkdir(parents=True, exist_ok=True)
        self.db = self.root / "studio.sqlite3"
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            conn.execute(
                "INSERT OR IGNORE INTO config VALUES(1, ?, 1)",
                (Settings().model_dump_json(),),
            )

    @contextmanager
    def connect(self, write=False):
        conn = sqlite3.connect(self.db, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA synchronous=FULL")
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            if write:
                conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def config(self, conn=None):
        return Settings.model_validate_json(self.settings_row(conn)["body"])

    def settings_row(self, conn=None):
        if conn is not None:
            return conn.execute(
                "SELECT body, revision FROM config WHERE id=1"
            ).fetchone()
        with self.connect() as reader:
            return self.settings_row(reader)

    def save_config(self, settings, revision=None):
        with self.connect(write=True) as conn:
            current = self.settings_row(conn)
            if revision is not None and current["revision"] != revision:
                raise Conflict(
                    "Settings changed in another session. Reload and try again."
                )
            old_settings = Settings.model_validate_json(current["body"])
            before = {
                board.pinterest_id for board in old_settings.boards if board.enabled
            }
            after = {board.pinterest_id for board in settings.boards if board.enabled}
            conn.executemany(
                """UPDATE pins SET state='pending',board=NULL,board_hint=NULL,approved=NULL,
                   retry_at=NULL,simulated=NULL WHERE board=? AND state='approved'""",
                [(board_id,) for board_id in before - after],
            )
            conn.executemany(
                "UPDATE pins SET board_hint=NULL WHERE board_hint=? AND state IN ('pending','approved','rejected','failed')",
                [(board_id,) for board_id in before - after],
            )
            conn.execute(
                "UPDATE config SET body=?, revision=revision+1 WHERE id=1",
                (settings.model_dump_json(),),
            )

    def pins(self, states=(), limit=60, offset=0):
        where = (
            "WHERE state IN (" + ",".join("?" for _ in states) + ")" if states else ""
        )
        with self.connect() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    f"SELECT * FROM pins {where} ORDER BY created DESC, rowid DESC LIMIT ? OFFSET ?",
                    (*states, limit, offset),
                )
            ]

    def pin(self, pin_id):
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM pins WHERE id=?", (pin_id,)).fetchone()
            return dict(row) if row else None

    def counts(self):
        with self.connect() as conn:
            return {
                row[0]: row[1]
                for row in conn.execute(
                    "SELECT state,count(*) FROM pins GROUP BY state"
                )
            }

    def metrics(self, day):
        with self.connect() as conn:
            return {
                "generated": conn.execute(
                    "SELECT count(*) FROM pins WHERE day=? AND replacement IS NULL",
                    (day,),
                ).fetchone()[0],
                "published": conn.execute(
                    "SELECT count(*) FROM pins WHERE published_day=?", (day,)
                ).fetchone()[0],
                "simulations": conn.execute(
                    "SELECT count(*) FROM pins WHERE simulated IS NOT NULL"
                ).fetchone()[0],
                "reserved": conn.execute(
                    "SELECT coalesce(sum(microusd),0) FROM spending WHERE day=?", (day,)
                ).fetchone()[0],
            }

    def reserve(self, day, micros):
        with self.connect(write=True) as conn:
            cfg = self.config(conn)
            if not cfg.paid_enabled or cfg.paused or micros <= 0:
                return False
            used = conn.execute(
                "SELECT microusd FROM spending WHERE day=?", (day,)
            ).fetchone()
            if (used[0] if used else 0) + micros > cfg.daily_budget_microusd:
                return False
            conn.execute(
                """INSERT INTO spending VALUES(?,?)
                            ON CONFLICT(day) DO UPDATE SET microusd=microusd+excluded.microusd""",
                (day, micros),
            )
            return True

    def event(self, at, level, message, pin=None, conn=None):
        if conn is None:
            with self.connect(write=True) as writer:
                self.event(at, level, message, pin, writer)
            return
        conn.execute(
            "INSERT INTO events(at,level,message,pin) VALUES(?,?,?,?)",
            (at, level, message, pin),
        )

    def events(self, limit=50, offset=0):
        with self.connect() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM events ORDER BY id DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                )
            ]

    def media(self, pin_id, variant):
        suffix = {
            "master": "master.png",
            "preview": "preview.jpg",
            "original": "original.img",
            "svg": "design.svg",
        }[variant]
        return self.images / f"{UUID(pin_id).hex}-{suffix}"

    def export_config(self):
        row = self.settings_row()
        return json.loads(row["body"]), row["revision"]
