"""SQLite memory. Lives on the Sprite's persistent disk, so the goblin remembers
every hourly market snapshot, every paper trade and every conversation."""
from __future__ import annotations

import json
import sqlite3
import statistics
import time
from pathlib import Path
from typing import Iterable

from .blizzard import ItemPrice

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
  ts INTEGER NOT NULL, source TEXT NOT NULL, item_id INTEGER NOT NULL,
  min_price INTEGER NOT NULL, market_price INTEGER NOT NULL, quantity INTEGER NOT NULL,
  PRIMARY KEY (ts, source, item_id)
);
CREATE INDEX IF NOT EXISTS snap_item ON snapshots(item_id, ts);
CREATE TABLE IF NOT EXISTS items (item_id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE IF NOT EXISTS recipes (
  recipe_id INTEGER PRIMARY KEY, profession TEXT, name TEXT,
  crafted_item_id INTEGER, crafted_qty REAL, reagents TEXT, fetched INTEGER
);
CREATE TABLE IF NOT EXISTS known_recipes (recipe_id INTEGER PRIMARY KEY, profession TEXT, name TEXT);
CREATE TABLE IF NOT EXISTS positions (
  item_id INTEGER PRIMARY KEY, qty INTEGER NOT NULL, cost INTEGER NOT NULL, opened INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, action TEXT, item_id INTEGER,
  qty INTEGER, price INTEGER, pnl INTEGER, note TEXT
);
CREATE TABLE IF NOT EXISTS equity (ts INTEGER PRIMARY KEY, value INTEGER);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, role TEXT, text TEXT
);
CREATE TABLE IF NOT EXISTS alerts (key TEXT PRIMARY KEY, ts INTEGER);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT);
"""


class Store:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    # ---------- key/value ----------
    def get(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set(self, key: str, value) -> None:
        self.db.execute(
            "INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )

    # ---------- snapshots ----------
    def save_snapshot(self, ts: int, source: str, prices: Iterable[ItemPrice]) -> int:
        rows = [(ts, source, p.item_id, p.min_price, p.market_price, p.quantity) for p in prices]
        self.db.execute("BEGIN")
        self.db.executemany("INSERT OR REPLACE INTO snapshots VALUES (?,?,?,?,?,?)", rows)
        self.db.execute("COMMIT")
        return len(rows)

    def prune(self, keep_days: int) -> None:
        cutoff = int(time.time()) - keep_days * 86400
        self.db.execute("DELETE FROM snapshots WHERE ts < ?", (cutoff,))

    def latest_ts(self, source: str) -> int | None:
        row = self.db.execute("SELECT MAX(ts) t FROM snapshots WHERE source=?", (source,)).fetchone()
        return row["t"]

    def snapshot_count(self) -> int:
        return self.db.execute("SELECT COUNT(DISTINCT ts) c FROM snapshots").fetchone()["c"]

    def current_prices(self) -> dict[int, sqlite3.Row]:
        """Latest price per item across sources (commodity beats realm)."""
        out: dict[int, sqlite3.Row] = {}
        for source in ("realm", "commodity"):
            ts = self.latest_ts(source)
            if ts is None:
                continue
            for row in self.db.execute(
                "SELECT * FROM snapshots WHERE source=? AND ts=?", (source, ts)
            ):
                out[row["item_id"]] = row
        return out

    def baselines(self, days: int = 7, min_points: int = 6) -> dict[int, int]:
        """Median market price per item over the last `days`, excluding the newest snapshot."""
        since = int(time.time()) - days * 86400
        hist: dict[int, list[int]] = {}
        latest = {s: self.latest_ts(s) for s in ("realm", "commodity")}
        for row in self.db.execute(
            "SELECT source, ts, item_id, market_price FROM snapshots WHERE ts >= ?", (since,)
        ):
            if row["ts"] == latest.get(row["source"]):
                continue
            hist.setdefault(row["item_id"], []).append(row["market_price"])
        return {k: int(statistics.median(v)) for k, v in hist.items() if len(v) >= min_points}

    def history(self, item_id: int, days: int = 7) -> list[tuple[int, int]]:
        since = int(time.time()) - days * 86400
        return [
            (r["ts"], r["market_price"])
            for r in self.db.execute(
                "SELECT ts, market_price FROM snapshots WHERE item_id=? AND ts>=? ORDER BY ts",
                (item_id, since),
            )
        ]

    # ---------- names ----------
    def names(self, ids: Iterable[int]) -> dict[int, str]:
        ids = list(ids)
        if not ids:
            return {}
        q = ",".join("?" * len(ids))
        return {r["item_id"]: r["name"] for r in self.db.execute(
            f"SELECT item_id, name FROM items WHERE item_id IN ({q})", ids)}

    def set_name(self, item_id: int, name: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO items VALUES (?,?)", (item_id, name))

    # ---------- recipes ----------
    def set_known_recipes(self, rows: list[tuple[str, int, str]]) -> None:
        self.db.execute("DELETE FROM known_recipes")
        self.db.executemany(
            "INSERT OR REPLACE INTO known_recipes VALUES (?,?,?)", [(rid, p, n) for p, rid, n in rows]
        )

    def recipes_missing_details(self, limit: int) -> list[sqlite3.Row]:
        return list(self.db.execute(
            "SELECT k.* FROM known_recipes k LEFT JOIN recipes r USING(recipe_id) "
            "WHERE r.recipe_id IS NULL LIMIT ?", (limit,)))

    def save_recipe(self, profession: str, recipe: dict | None, recipe_id: int, name: str) -> None:
        if recipe is None:  # not craftable into an item (e.g. enchant) -> remember so we skip it
            self.db.execute(
                "INSERT OR REPLACE INTO recipes VALUES (?,?,?,?,?,?,?)",
                (recipe_id, profession, name, None, None, None, int(time.time())),
            )
            return
        self.db.execute(
            "INSERT OR REPLACE INTO recipes VALUES (?,?,?,?,?,?,?)",
            (recipe_id, profession, recipe["name"] or name, recipe["crafted_item_id"],
             recipe["crafted_qty"], json.dumps(recipe["reagents"]), int(time.time())),
        )

    def craftable_recipes(self) -> list[sqlite3.Row]:
        return list(self.db.execute(
            "SELECT r.* FROM recipes r JOIN known_recipes k USING(recipe_id) "
            "WHERE r.crafted_item_id IS NOT NULL"))

    # ---------- paper trading ----------
    def positions(self) -> list[sqlite3.Row]:
        return list(self.db.execute("SELECT * FROM positions"))

    def open_position(self, ts: int, item_id: int, qty: int, price: int, note: str) -> None:
        self.db.execute("INSERT INTO positions VALUES (?,?,?,?)", (item_id, qty, qty * price, ts))
        self.db.execute(
            "INSERT INTO ledger(ts,action,item_id,qty,price,pnl,note) VALUES (?,?,?,?,?,?,?)",
            (ts, "buy", item_id, qty, price, 0, note),
        )

    def close_position(self, ts: int, item_id: int, price: int, pnl: int, note: str) -> None:
        pos = self.db.execute("SELECT * FROM positions WHERE item_id=?", (item_id,)).fetchone()
        self.db.execute("DELETE FROM positions WHERE item_id=?", (item_id,))
        self.db.execute(
            "INSERT INTO ledger(ts,action,item_id,qty,price,pnl,note) VALUES (?,?,?,?,?,?,?)",
            (ts, "sell", item_id, pos["qty"], price, pnl, note),
        )

    def ledger(self, limit: int = 30) -> list[sqlite3.Row]:
        return list(self.db.execute("SELECT * FROM ledger ORDER BY id DESC LIMIT ?", (limit,)))

    def record_equity(self, ts: int, value: int) -> None:
        self.db.execute("INSERT OR REPLACE INTO equity VALUES (?,?)", (ts, value))

    def equity_curve(self) -> list[tuple[int, int]]:
        return [(r["ts"], r["value"]) for r in self.db.execute("SELECT * FROM equity ORDER BY ts")]

    # ---------- chat + alerts ----------
    def add_message(self, role: str, text: str) -> None:
        self.db.execute("INSERT INTO messages(ts,role,text) VALUES (?,?,?)", (int(time.time()), role, text))

    def messages(self, limit: int = 20, roles: tuple[str, ...] = ("user", "uncle", "rant")) -> list[sqlite3.Row]:
        q = ",".join("?" * len(roles))
        rows = list(self.db.execute(
            f"SELECT * FROM messages WHERE role IN ({q}) ORDER BY id DESC LIMIT ?", (*roles, limit)))
        return rows[::-1]

    def count_messages_since(self, role: str, since: int) -> int:
        return self.db.execute(
            "SELECT COUNT(*) c FROM messages WHERE role=? AND ts>=?", (role, since)).fetchone()["c"]

    def alert_once(self, key: str, cooldown_s: int) -> bool:
        """True if this alert hasn't fired within the cooldown (and marks it fired)."""
        now = int(time.time())
        row = self.db.execute("SELECT ts FROM alerts WHERE key=?", (key,)).fetchone()
        if row and now - row["ts"] < cooldown_s:
            return False
        self.db.execute("INSERT OR REPLACE INTO alerts VALUES (?,?)", (key, now))
        return True
