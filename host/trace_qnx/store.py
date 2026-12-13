"""SQLite evidence store: runs, their immutable evidence events, verdicts and AI output.

One connection guarded by a lock, so a Store can be shared by the HTTP server threads, the run
executor thread and the CLI. WAL mode lets other processes (e.g. ``trace runs`` while ``trace
serve`` is running a scenario) read concurrently.

Evidence events are stored verbatim as JSON and are never modified. AI output lives in its own
table and is never mixed into evidence.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
    run_id          TEXT PRIMARY KEY,
    scenario        TEXT NOT NULL,
    target          TEXT NOT NULL,
    simulated       INTEGER NOT NULL DEFAULT 0,
    scenario_yaml   TEXT NOT NULL DEFAULT '',
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    verdict_json    TEXT,
    verdict_passed  INTEGER,
    violations      INTEGER NOT NULL DEFAULT 0,
    event_count     INTEGER NOT NULL DEFAULT 0,
    target_info     TEXT,
    run_meta        TEXT
);
CREATE INDEX IF NOT EXISTS runs_started ON runs(started_at);
CREATE TABLE IF NOT EXISTS events (
    run_id  TEXT NOT NULL,
    seq     INTEGER NOT NULL,
    kind    TEXT NOT NULL,
    t_ns    INTEGER,
    body    TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);
CREATE TABLE IF NOT EXISTS ai_outputs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT NOT NULL,
    kind        TEXT NOT NULL,
    payload     TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ai_run ON ai_outputs(run_id);
"""


def utc_now() -> str:
    """Current UTC time as ISO-8601 with millisecond precision and a 'Z' suffix."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class StoreError(Exception):
    pass


class Store:
    """Thread-safe SQLite evidence store at ``db_path`` (parent directories are created)."""

    def __init__(self, db_path: str | os.PathLike[str]) -> None:
        self.db_path = os.fspath(db_path)
        if self.db_path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30.0)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            if self.db_path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.executescript(_SCHEMA)
            self._db.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
                             (str(SCHEMA_VERSION),))
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ runs

    def create_run(self, run_id: str, scenario: str, target: str, simulated: bool,
                   scenario_yaml: str, *, meta: dict | None = None) -> None:
        """Register a new run. ``meta`` (optional) holds host-side context such as the contract
        models used, which reports and Studio use for deadlines and decoding."""
        with self._lock:
            try:
                self._db.execute(
                    "INSERT INTO runs(run_id, scenario, target, simulated, scenario_yaml, started_at, run_meta) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (run_id, scenario, target, 1 if simulated else 0, scenario_yaml, utc_now(),
                     json.dumps(meta) if meta is not None else None))
                self._db.commit()
            except sqlite3.IntegrityError as exc:
                raise StoreError(f"run '{run_id}' already exists") from exc

    def set_run_meta(self, run_id: str, meta: dict) -> None:
        with self._lock:
            self._db.execute("UPDATE runs SET run_meta = ? WHERE run_id = ?", (json.dumps(meta), run_id))
            self._db.commit()

    def add_event(self, run_id: str, event: dict) -> None:
        """Append one evidence event (idempotent per (run_id, seq)).

        Side effects on the run row: violation counter, event counter, target info from
        ``run_start``, and the simulated flag if any event says ``"simulated": true``.
        """
        seq = event.get("seq")
        if not isinstance(seq, int) or isinstance(seq, bool):
            raise StoreError(f"event without integer seq: {str(event)[:120]}")
        kind = str(event.get("kind", "?"))
        t_ns = event.get("t_ns") if isinstance(event.get("t_ns"), int) else None
        body = json.dumps(event, separators=(",", ":"), ensure_ascii=False)
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO events(run_id, seq, kind, t_ns, body) VALUES (?, ?, ?, ?, ?)",
                (run_id, seq, kind, t_ns, body))
            if cur.rowcount:
                self._db.execute(
                    "UPDATE runs SET event_count = event_count + 1, violations = violations + ? WHERE run_id = ?",
                    (1 if kind == "violation" else 0, run_id))
                if event.get("simulated") is True:
                    self._db.execute("UPDATE runs SET simulated = 1 WHERE run_id = ? AND simulated = 0", (run_id,))
                if kind == "run_start" and isinstance(event.get("target"), dict):
                    self._db.execute("UPDATE runs SET target_info = ? WHERE run_id = ?",
                                     (json.dumps(event["target"]), run_id))
            self._db.commit()

    def finish_run(self, run_id: str, verdict: dict) -> None:
        with self._lock:
            passed = verdict.get("passed")
            self._db.execute(
                "UPDATE runs SET finished_at = ?, verdict_json = ?, verdict_passed = ? WHERE run_id = ?",
                (utc_now(), json.dumps(verdict), None if passed is None else (1 if passed else 0), run_id))
            self._db.commit()

    def import_run(self, run: dict, events: list[dict]) -> None:
        """Store a finished run recorded elsewhere, as :meth:`get_run` and :meth:`get_events` returned it."""
        with self._lock:
            self.create_run(run["run_id"], run["scenario"], run["target"], run["simulated"], run["scenario_yaml"],
                            meta=run["meta"])
            self._db.executemany(
                "INSERT INTO events(run_id, seq, kind, t_ns, body) VALUES (?, ?, ?, ?, ?)",
                [(run["run_id"], e["seq"], str(e.get("kind", "?")), e.get("t_ns"),
                  json.dumps(e, separators=(",", ":"), ensure_ascii=False)) for e in events])
            self._db.execute(
                "UPDATE runs SET started_at = ?, finished_at = ?, verdict_json = ?, verdict_passed = ?, violations = ?, "
                "event_count = ?, target_info = ? WHERE run_id = ?",
                (run["started_at"], run["finished_at"], json.dumps(run["verdict"]), run["verdict_passed"],
                 run["violations"], len(events), json.dumps(run["target_info"]), run["run_id"]))
            self._db.commit()

    def delete_run(self, run_id: str) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))
            self._db.execute("DELETE FROM events WHERE run_id = ?", (run_id,))
            self._db.execute("DELETE FROM ai_outputs WHERE run_id = ?", (run_id,))
            self._db.commit()
            return cur.rowcount > 0

    @staticmethod
    def _summary(row: sqlite3.Row) -> dict[str, Any]:
        passed = row["verdict_passed"]
        return {
            "run_id": row["run_id"],
            "scenario": row["scenario"],
            "target": row["target"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "verdict_passed": None if passed is None else bool(passed),
            "violations": row["violations"],
            "simulated": bool(row["simulated"]),
        }

    def list_runs(self) -> list[dict]:
        """All runs, newest first."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM runs ORDER BY started_at DESC, rowid DESC").fetchall()
        return [self._summary(r) for r in rows]

    def get_run(self, run_id: str) -> dict | None:
        """Run summary plus ``verdict`` (dict|None), ``scenario_yaml``, ``target_info``, ``meta``,
        ``event_count``."""
        with self._lock:
            row = self._db.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        out = self._summary(row)
        out["verdict"] = json.loads(row["verdict_json"]) if row["verdict_json"] else None
        out["scenario_yaml"] = row["scenario_yaml"]
        out["target_info"] = json.loads(row["target_info"]) if row["target_info"] else None
        out["meta"] = json.loads(row["run_meta"]) if row["run_meta"] else None
        out["event_count"] = row["event_count"]
        return out

    def find_runs(self, prefix: str) -> list[str]:
        """Run ids starting with ``prefix`` (for CLI convenience), newest first."""
        escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self._lock:
            rows = self._db.execute("SELECT run_id FROM runs WHERE run_id LIKE ? ESCAPE '\\' "
                                    "ORDER BY started_at DESC", (escaped + "%",)).fetchall()
        return [r["run_id"] for r in rows]

    # ------------------------------------------------------------------ events

    def get_events(self, run_id: str, since_seq: int = 0, limit: int | None = None) -> list[dict]:
        """Events of a run with ``seq > since_seq``, in seq order (at most ``limit`` of them)."""
        sql = "SELECT body FROM events WHERE run_id = ? AND seq > ? ORDER BY seq"
        params: tuple = (run_id, since_seq)
        if limit is not None:
            sql += " LIMIT ?"
            params += (max(0, int(limit)),)
        with self._lock:
            rows = self._db.execute(sql, params).fetchall()
        return [json.loads(r["body"]) for r in rows]

    # ------------------------------------------------------------------ AI output

    def save_ai(self, run_id: str, kind: str, payload: dict) -> None:
        with self._lock:
            self._db.execute("INSERT INTO ai_outputs(run_id, kind, payload, created_at) VALUES (?, ?, ?, ?)",
                             (run_id, kind, json.dumps(payload, ensure_ascii=False), utc_now()))
            self._db.commit()

    def get_ai(self, run_id: str) -> list[dict]:
        """AI outputs for a run, oldest first: ``[{id, run_id, kind, payload, created_at}]``."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM ai_outputs WHERE run_id = ? ORDER BY id", (run_id,)).fetchall()
        return [{"id": r["id"], "run_id": r["run_id"], "kind": r["kind"], "payload": json.loads(r["payload"]),
                 "created_at": r["created_at"]} for r in rows]
