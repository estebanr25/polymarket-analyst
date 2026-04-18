"""
Telegram notifier for Polymarket alerts.

Uses python-telegram-bot v20+ (fully async). Reads credentials from .env.
If TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID are absent, all sends are no-ops
and a single warning is emitted on first use.

Message format uses MarkdownV1 (ParseMode.MARKDOWN) — simple, readable,
and doesn't require escaping every punctuation mark.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import TYPE_CHECKING

from dotenv import load_dotenv

if TYPE_CHECKING:
    from polymarket.fetcher import Market

load_dotenv()
logger = logging.getLogger(__name__)

_warned_missing = False   # emit missing-config warning at most once


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _get_credentials() -> tuple[str | None, str | None]:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip() or None
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip() or None
    return token, chat_id


def _fmt_vol(vol: float) -> str:
    if vol >= 1_000_000:
        return f"${vol / 1_000_000:.1f}M"
    if vol >= 1_000:
        return f"${vol / 1_000:.1f}K"
    return f"${vol:.0f}"


def _fmt_date(dt: datetime | None) -> str:
    return dt.strftime("%b %d, %Y") if dt else "—"


def _score_display(score: float) -> int:
    """Normalise value_score (pp) to a 0-100 integer for display."""
    return min(100, int(abs(score) * 2))


def _escape_md(text: str) -> str:
    """Escape characters that have special meaning in MarkdownV1."""
    for ch in ("*", "_", "`", "["):
        text = text.replace(ch, f"\\{ch}")
    return text


def _market_block(m: "Market", reason: str) -> str:
    """
    Format a single market as a Telegram MarkdownV1 alert block.
    """
    question = m.question[:80] + ("…" if len(m.question) > 80 else "")
    q = _escape_md(question)
    yes_pct = round(m.yes_price * 100)
    no_pct = round(m.no_price * 100)
    score = _score_display(m.value_score)
    vol = _fmt_vol(m.volume_24h)
    closes = _fmt_date(m.end_date)

    lines = [
        f"📊 *{q}*",
        "",
        f"YES: {yes_pct}% | NO: {no_pct}%",
        f"💰 Volumen 24h: {vol}",
        f"📅 Cierra: {closes}",
        f"⚡ Value Score: {score}/100",
    ]
    if m.url:
        lines.append(f"🔗 [Ver mercado]({m.url})")
    lines += ["", f"_Razón: {reason}_"]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Notifier class
# ---------------------------------------------------------------------------

class Notifier:
    """
    Wraps python-telegram-bot for one-shot message sending.

    Each `send_*` call creates a fresh Bot context, sends the message,
    and closes — no persistent connection needed for a polling daemon.
    """

    def __init__(self) -> None:
        global _warned_missing
        self._token, self._chat_id = _get_credentials()
        self.available = bool(self._token and self._chat_id)
        if not self.available and not _warned_missing:
            logger.warning(
                "TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID no configurados — "
                "notificaciones desactivadas. Ver .env.example para instrucciones."
            )
            _warned_missing = True

    async def send_text(self, text: str) -> bool:
        """
        Send a raw MarkdownV1 message.  Returns True on success, False on error.
        Never raises — failures are logged only.
        """
        if not self.available:
            return False
        try:
            from telegram import Bot
            from telegram.constants import ParseMode

            bot = Bot(token=self._token)
            async with bot:
                await bot.send_message(
                    chat_id=self._chat_id,
                    text=text,
                    parse_mode=ParseMode.MARKDOWN,
                    disable_web_page_preview=True,
                )
            return True
        except Exception as exc:
            logger.error("Telegram send falló: %s", exc)
            return False

    async def send_alerts(self, alerts: list[tuple["Market", str]]) -> None:
        """
        Batch and send alert messages (max 5 markets per Telegram message).
        """
        if not self.available or not alerts:
            return

        BATCH = 5
        for i in range(0, len(alerts), BATCH):
            batch = alerts[i : i + BATCH]
            count = len(alerts)
            header = (
                f"🔔 *Polymarket Alert*"
                + (f" ({count} mercados)" if count > 1 else "")
                + "\n\n"
            )
            body = "\n\n\u2015\u2015\u2015\n\n".join(
                _market_block(m, reason) for m, reason in batch
            )
            await self.send_text(header + body)

    async def send_daily_summary(
        self,
        *,
        markets_analyzed: int,
        alerts_today: int,
        top_market: "Market | None",
        portfolio_summary: dict,
    ) -> None:
        """Daily 9 AM Colombia summary message."""
        if not self.available:
            return

        top_line = "—"
        if top_market:
            q = top_market.question[:60] + ("…" if len(top_market.question) > 60 else "")
            top_line = f"{_escape_md(q)} — Score {_score_display(top_market.value_score)}"

        pnl = portfolio_summary.get("total_pnl", 0.0)
        pnl_emoji = "📈" if pnl >= 0 else "📉"
        open_bets = portfolio_summary.get("open_bets", 0)

        text = (
            "📈 *Resumen diario Polymarket*\n\n"
            f"Mercados analizados: {markets_analyzed}\n"
            f"Alertas hoy: {alerts_today}\n"
            f"Top mercado del día: {top_line}\n\n"
            "💼 *Tu portafolio*\n"
            f"Apuestas abiertas: {open_bets}\n"
            f"P&L estimado: {pnl:+.2f} {pnl_emoji}"
        )
        await self.send_text(text)

    async def send_startup(self) -> None:
        await self.send_text(
            "🟢 *Polymarket watcher iniciado.*\n"
            "Revisaré mercados cada hora y te avisaré si aparece algo interesante."
        )

    async def send_shutdown(self) -> None:
        await self.send_text("🔴 *Watcher detenido.*")

    async def send_test(self) -> bool:
        """
        Send a dummy alert to verify the bot works.
        Returns True on success.
        """
        from polymarket.fetcher import Market
        from datetime import timezone

        dummy = Market(
            condition_id="test-0x000",
            question="Will this Telegram notification work correctly?",
            category="test",
            yes_price=0.72,
            no_price=0.28,
            volume_24h=4200.0,
            volume_total=42000.0,
            end_date=datetime(2025, 12, 15, tzinfo=timezone.utc),
            url="https://polymarket.com",
        )
        dummy.value_score = 38.5

        await self.send_alerts([(dummy, "Nuevo mercado con value score alto")])
        return self.available
