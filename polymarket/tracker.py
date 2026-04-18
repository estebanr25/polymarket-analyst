"""
Portfolio tracker — local SQLite DB for manual bet tracking.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

DB_PATH = Path(__file__).parent.parent / "data" / "portfolio.db"


@dataclass
class Bet:
    id: int
    market_question: str
    condition_id: str
    side: Literal["YES", "NO"]
    entry_price: float       # 0-1
    amount_usdc: float
    current_price: float     # 0-1 — updated manually or via refresh
    status: Literal["open", "resolved"]
    resolved_price: float | None  # 1.0 = win, 0.0 = loss
    created_at: str
    updated_at: str

    @property
    def pnl(self) -> float:
        """Unrealised (open) or realised (resolved) P&L in USDC."""
        shares = self.amount_usdc / self.entry_price if self.entry_price > 0 else 0
        if self.status == "resolved" and self.resolved_price is not None:
            return shares * self.resolved_price - self.amount_usdc
        return shares * self.current_price - self.amount_usdc

    @property
    def pnl_pct(self) -> float:
        if self.amount_usdc == 0:
            return 0.0
        return self.pnl / self.amount_usdc * 100


# ---------------------------------------------------------------------------
# DB setup
# ---------------------------------------------------------------------------

def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    with _conn() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS bets (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                market_question TEXT    NOT NULL,
                condition_id    TEXT    NOT NULL DEFAULT '',
                side            TEXT    NOT NULL CHECK(side IN ('YES','NO')),
                entry_price     REAL    NOT NULL,
                amount_usdc     REAL    NOT NULL,
                current_price   REAL    NOT NULL,
                status          TEXT    NOT NULL DEFAULT 'open'
                                        CHECK(status IN ('open','resolved')),
                resolved_price  REAL,
                created_at      TEXT    NOT NULL,
                updated_at      TEXT    NOT NULL
            )
        """)
        # Migration: add condition_id column if missing (backwards compat)
        cols = {row[1] for row in con.execute("PRAGMA table_info(bets)")}
        if "condition_id" not in cols:
            con.execute("ALTER TABLE bets ADD COLUMN condition_id TEXT NOT NULL DEFAULT ''")


def _row_to_bet(row: sqlite3.Row) -> Bet:
    return Bet(
        id=row["id"],
        market_question=row["market_question"],
        condition_id=row["condition_id"],
        side=row["side"],
        entry_price=row["entry_price"],
        amount_usdc=row["amount_usdc"],
        current_price=row["current_price"],
        status=row["status"],
        resolved_price=row["resolved_price"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------

def add_bet(
    market_question: str,
    side: Literal["YES", "NO"],
    entry_price: float,
    amount_usdc: float,
    condition_id: str = "",
) -> Bet:
    init_db()
    now = _now()
    con = _conn()
    try:
        cur = con.execute(
            """INSERT INTO bets
               (market_question, condition_id, side, entry_price, amount_usdc,
                current_price, status, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (market_question, condition_id, side.upper(), entry_price,
             amount_usdc, entry_price, "open", now, now),
        )
        new_id = cur.lastrowid
        con.commit()
    finally:
        con.close()
    return get_bet(new_id)


def get_bet(bet_id: int) -> Bet:
    init_db()
    with _conn() as con:
        row = con.execute("SELECT * FROM bets WHERE id=?", (bet_id,)).fetchone()
        if not row:
            raise ValueError(f"Bet {bet_id} not found.")
        return _row_to_bet(row)


def list_bets(status: str | None = None) -> list[Bet]:
    init_db()
    with _conn() as con:
        if status:
            rows = con.execute("SELECT * FROM bets WHERE status=? ORDER BY id", (status,)).fetchall()
        else:
            rows = con.execute("SELECT * FROM bets ORDER BY id").fetchall()
        return [_row_to_bet(r) for r in rows]


def update_bet(
    bet_id: int,
    *,
    current_price: float | None = None,
    status: Literal["open", "resolved"] | None = None,
    resolved_price: float | None = None,
) -> Bet:
    init_db()
    bet = get_bet(bet_id)
    new_price = current_price if current_price is not None else bet.current_price
    new_status = status if status is not None else bet.status
    new_resolved = resolved_price if resolved_price is not None else bet.resolved_price
    now = _now()
    with _conn() as con:
        con.execute(
            """UPDATE bets SET current_price=?, status=?, resolved_price=?, updated_at=?
               WHERE id=?""",
            (new_price, new_status, new_resolved, now, bet_id),
        )
    return get_bet(bet_id)


def delete_bet(bet_id: int) -> None:
    init_db()
    with _conn() as con:
        con.execute("DELETE FROM bets WHERE id=?", (bet_id,))


def portfolio_summary() -> dict:
    bets = list_bets()
    invested = sum(b.amount_usdc for b in bets if b.status == "open")
    total_pnl = sum(b.pnl for b in bets)
    open_pnl = sum(b.pnl for b in bets if b.status == "open")
    realised_pnl = sum(b.pnl for b in bets if b.status == "resolved")
    return {
        "total_bets": len(bets),
        "open_bets": sum(1 for b in bets if b.status == "open"),
        "resolved_bets": sum(1 for b in bets if b.status == "resolved"),
        "invested_usdc": round(invested, 2),
        "total_pnl": round(total_pnl, 2),
        "open_pnl": round(open_pnl, 2),
        "realised_pnl": round(realised_pnl, 2),
    }
