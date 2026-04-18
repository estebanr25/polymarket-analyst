"""
Watch daemon — hourly analysis, run-to-run diff, alert detection.
Also owns the watch_history SQLite table (same DB as the portfolio tracker).
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from polymarket.fetcher import Market
from polymarket.tracker import DB_PATH  # share the same database file

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Tuning constants
# ---------------------------------------------------------------------------

SCORE_CHANGE_THRESHOLD = 15.0   # pp — alert if score shifts this much
MIN_SCORE_TO_ALERT = 20.0       # |value_score| floor to be alert-worthy
MAX_RUNS_TO_KEEP = 10           # prune old runs to cap DB growth


# ---------------------------------------------------------------------------
# DB bootstrap
# ---------------------------------------------------------------------------

def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_watch_db() -> None:
    with _conn() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS watch_history (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                condition_id TEXT NOT NULL,
                question     TEXT NOT NULL,
                value_score  REAL NOT NULL,
                yes_price    REAL NOT NULL,
                volume       REAL NOT NULL,
                alerted_at   TEXT,          -- NULL = not alerted this run
                run_at       TEXT NOT NULL  -- ISO UTC timestamp grouping a run
            )
        """)
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_wh_run_at ON watch_history(run_at)"
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_wh_cid ON watch_history(condition_id, run_at)"
        )


# ---------------------------------------------------------------------------
# Run persistence
# ---------------------------------------------------------------------------

def _last_run_ts() -> str | None:
    with _conn() as con:
        row = con.execute(
            "SELECT MAX(run_at) AS ts FROM watch_history"
        ).fetchone()
        return row["ts"] if row else None


def get_last_run() -> dict[str, dict]:
    """
    Return {condition_id: {value_score, yes_price, volume}} for the most
    recent saved run. Returns an empty dict on the first-ever run.
    """
    ts = _last_run_ts()
    if not ts:
        return {}
    with _conn() as con:
        rows = con.execute(
            """SELECT condition_id, value_score, yes_price, volume
               FROM watch_history WHERE run_at = ?""",
            (ts,),
        ).fetchall()
    return {
        r["condition_id"]: {
            "value_score": r["value_score"],
            "yes_price":   r["yes_price"],
            "volume":      r["volume"],
        }
        for r in rows
    }


def save_run(markets: list[Market], alerted_ids: set[str]) -> None:
    """
    Persist the current run's markets to watch_history, then prune old runs.
    alerted_ids: condition_ids for which an alert was sent this run.
    """
    run_at = datetime.now(timezone.utc).isoformat()
    now_iso = run_at

    con = _conn()
    try:
        for m in markets:
            alerted_at = now_iso if m.condition_id in alerted_ids else None
            con.execute(
                """INSERT INTO watch_history
                   (condition_id, question, value_score, yes_price, volume, alerted_at, run_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (m.condition_id, m.question, m.value_score,
                 m.yes_price, m.volume_24h, alerted_at, run_at),
            )
        con.commit()
        _prune_old_runs(con)
        con.commit()
    finally:
        con.close()


def _prune_old_runs(con: sqlite3.Connection) -> None:
    """Delete rows belonging to runs beyond the MAX_RUNS_TO_KEEP most recent."""
    old = con.execute(
        """SELECT DISTINCT run_at FROM watch_history
           ORDER BY run_at DESC LIMIT -1 OFFSET ?""",
        (MAX_RUNS_TO_KEEP,),
    ).fetchall()
    for row in old:
        con.execute("DELETE FROM watch_history WHERE run_at = ?", (row["run_at"],))


def alerts_sent_today() -> int:
    """Count distinct markets alerted since UTC midnight today."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with _conn() as con:
        row = con.execute(
            "SELECT COUNT(*) AS n FROM watch_history WHERE alerted_at LIKE ?",
            (f"{today}%",),
        ).fetchone()
    return int(row["n"]) if row else 0


# ---------------------------------------------------------------------------
# Alert detection logic
# ---------------------------------------------------------------------------

def find_alerts(
    current_top: list[Market],
    prev_run: dict[str, dict],
) -> list[tuple[Market, str]]:
    """
    Diff current_top against prev_run and return (Market, reason) pairs
    that deserve a Telegram alert.

    Rules:
    - New market (not in prev_run) with |value_score| >= MIN_SCORE_TO_ALERT
    - Existing market whose value_score shifted >= SCORE_CHANGE_THRESHOLD pp
    """
    alerts: list[tuple[Market, str]] = []

    for m in current_top:
        if abs(m.value_score) < MIN_SCORE_TO_ALERT:
            continue

        prev = prev_run.get(m.condition_id)

        if prev is None:
            alerts.append((m, "Nuevo mercado con value score alto"))
        else:
            change = m.value_score - prev["value_score"]
            if abs(change) >= SCORE_CHANGE_THRESHOLD:
                tag = (
                    f"Value score subió {change:+.0f}pp"
                    if change > 0
                    else f"Value score bajó {change:+.0f}pp"
                )
                alerts.append((m, tag))

    return alerts
