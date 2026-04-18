#!/usr/bin/env python3
"""
Polymarket Analyst CLI

Usage:
  python main.py list [--category CATEGORY] [--min-volume N]
  python main.py analyze [--top N] [--fetch-books]
  python main.py search --query QUERY
  python main.py market CONDITION_ID
  python main.py compare [--top N]
  python main.py watch [--interval MINUTES]
  python main.py test-notify
  python main.py add-bet
  python main.py update-bet BET_ID
  python main.py show-pnl
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime, timedelta, timezone

from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.prompt import FloatPrompt, Prompt
from rich.table import Table
from rich import box

import config
from polymarket.fetcher import Market, fetch_markets, fetch_trades
from polymarket.analyzer import analyze_markets, market_deep_dive
from polymarket.external import compare_markets
from polymarket import tracker

console = Console()
logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")


# ---------------------------------------------------------------------------
# Shared formatting helpers
# ---------------------------------------------------------------------------

def _fmt_pct(val: float) -> str:
    return f"{val * 100:.1f}%"


def _fmt_vol(vol: float) -> str:
    if vol >= 1_000_000:
        return f"${vol/1_000_000:.1f}M"
    if vol >= 1_000:
        return f"${vol/1_000:.1f}K"
    return f"${vol:.0f}"


def _fmt_date(dt: datetime | None) -> str:
    if not dt:
        return "—"
    return dt.strftime("%Y-%m-%d")


def _truncate(s: str, n: int = 55) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def _flag_str(m: Market) -> str:
    flags = []
    if m.spread_anomaly:
        flags.append("[yellow]SPREAD[/yellow]")
    if m.longshot:
        flags.append("[cyan]LONG[/cyan]")
    if m.liquidity_flag:
        flags.append("[red]THIN[/red]")
    if m.momentum:
        flags.append("[green]MOM[/green]")
    return " ".join(flags) if flags else "—"


def _value_score_color(score: float) -> str:
    if score > 10:
        return f"[green]+{score:.1f}[/green]"
    if score < -10:
        return f"[red]{score:.1f}[/red]"
    return f"{score:.1f}"


def _build_market_table(markets: list[Market], title: str = "Markets") -> Table:
    table = Table(
        title=title,
        box=box.ROUNDED,
        show_lines=False,
        header_style="bold magenta",
        highlight=True,
    )
    table.add_column("Question", style="white", max_width=55, no_wrap=True)
    table.add_column("Cat", style="dim", max_width=12, no_wrap=True)
    table.add_column("YES%", justify="right")
    table.add_column("NO%", justify="right")
    table.add_column("Vol 24h", justify="right")
    table.add_column("End Date", justify="center")
    table.add_column("Score", justify="right")
    table.add_column("Flags", justify="left")

    for m in markets:
        yes_style = "green" if m.yes_price < 0.15 else ("red" if m.yes_price > 0.85 else "white")
        table.add_row(
            _truncate(m.question),
            _truncate(m.category, 12),
            f"[{yes_style}]{_fmt_pct(m.yes_price)}[/{yes_style}]",
            _fmt_pct(m.no_price),
            _fmt_vol(m.volume_24h),
            _fmt_date(m.end_date),
            _value_score_color(m.value_score),
            _flag_str(m),
        )
    return table


# ---------------------------------------------------------------------------
# Commands — market browsing
# ---------------------------------------------------------------------------

def cmd_list(args: argparse.Namespace) -> None:
    console.print(f"[bold]Fetching markets…[/bold] (min_volume=${args.min_volume})")
    markets = fetch_markets(
        category=args.category,
        min_volume=args.min_volume,
        max_markets=config.MAX_MARKETS,
    )
    markets = analyze_markets(markets)

    if not markets:
        console.print("[yellow]No markets found matching your filters.[/yellow]")
        return

    title = f"Active Markets ({len(markets)} total)"
    if args.category:
        title += f" · category={args.category}"
    console.print(_build_market_table(markets, title=title))
    console.print(f"[dim]Showing {len(markets)} markets · Score = base_rate deviation in pp[/dim]")


def cmd_analyze(args: argparse.Namespace) -> None:
    console.print(f"[bold]Analyzing top {args.top} markets by value score…[/bold]")
    markets = fetch_markets(max_markets=config.MAX_MARKETS)
    markets = analyze_markets(markets, fetch_books=args.fetch_books)
    top = markets[: args.top]

    if not top:
        console.print("[yellow]No markets returned.[/yellow]")
        return

    console.print(_build_market_table(top, title=f"Top {len(top)} by |Value Score|"))

    anomalies = [m for m in top if m.spread_anomaly]
    longshots  = [m for m in top if m.longshot]
    thin       = [m for m in top if m.liquidity_flag]
    mom        = [m for m in top if m.momentum]

    console.print(
        Panel(
            f"Spread anomalies: [yellow]{len(anomalies)}[/yellow]  "
            f"Longshots: [cyan]{len(longshots)}[/cyan]  "
            f"Thin liquidity: [red]{len(thin)}[/red]  "
            f"Momentum: [green]{len(mom)}[/green]",
            title="Signal Summary",
            border_style="dim",
        )
    )


def cmd_search(args: argparse.Namespace) -> None:
    console.print(f"[bold]Searching for:[/bold] {args.query}")
    markets = fetch_markets(keyword=args.query, max_markets=config.MAX_MARKETS)
    markets = analyze_markets(markets)

    if not markets:
        console.print("[yellow]No markets matched your query.[/yellow]")
        return

    console.print(
        _build_market_table(
            markets,
            title=f'Search results: "{args.query}" ({len(markets)} found)',
        )
    )


def cmd_market(args: argparse.Namespace) -> None:
    condition_id = args.condition_id
    console.print(f"[bold]Looking up market:[/bold] {condition_id}")

    all_markets = fetch_markets(max_markets=config.MAX_MARKETS, min_volume=0)
    market = next((m for m in all_markets if m.condition_id == condition_id), None)

    if not market:
        console.print(f"[red]Market {condition_id} not found in active markets.[/red]")
        return

    analyze_markets([market], fetch_books=True)

    console.print(
        Panel(
            f"[bold]{market.question}[/bold]\n"
            f"Category : {market.category}\n"
            f"YES      : [green]{_fmt_pct(market.yes_price)}[/green]  "
            f"NO : [red]{_fmt_pct(market.no_price)}[/red]\n"
            f"Vol 24h  : {_fmt_vol(market.volume_24h)}  "
            f"Total: {_fmt_vol(market.volume_total)}\n"
            f"Ends     : {_fmt_date(market.end_date)}\n"
            f"Value Score: {_value_score_color(market.value_score)} pp\n"
            f"Flags    : {_flag_str(market)}\n"
            f"URL      : {market.url}",
            title="Market Detail",
            border_style="blue",
        )
    )

    dive = market_deep_dive(market)
    _print_orderbook_summary(dive)

    console.print("[bold]Recent Trades[/bold]")
    trades = fetch_trades(condition_id, limit=20)
    if not trades:
        console.print("[dim]No recent trades found.[/dim]")
    else:
        _print_trades(trades)


def _print_orderbook_summary(dive: dict) -> None:
    console.print(
        f"YES orderbook depth: [cyan]${dive['yes_depth']:.0f} USDC[/cyan]"
        + (" [red](THIN)[/red]" if dive["yes_thin"] else "")
    )
    console.print(
        f"NO  orderbook depth: [cyan]${dive['no_depth']:.0f} USDC[/cyan]"
        + (" [red](THIN)[/red]" if dive["no_thin"] else "")
    )


def _print_trades(trades: list[dict]) -> None:
    tbl = Table(box=box.SIMPLE, header_style="bold")
    tbl.add_column("Side", justify="center")
    tbl.add_column("Price", justify="right")
    tbl.add_column("Size", justify="right")
    tbl.add_column("Time")
    for t in trades[:20]:
        side  = t.get("side") or t.get("outcome", "?")
        price = t.get("price", "?")
        size  = t.get("size") or t.get("amount", "?")
        ts    = t.get("timestamp") or t.get("created_at") or "?"
        if isinstance(ts, (int, float)):
            ts = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%m-%d %H:%M")
        side_str = (
            "[green]YES[/green]"
            if str(side).upper() in ("YES", "BUY")
            else "[red]NO[/red]"
        )
        tbl.add_row(side_str, str(price), str(size), str(ts)[:16])
    console.print(tbl)


def cmd_compare(args: argparse.Namespace) -> None:
    console.print("[bold]Loading Polymarket markets…[/bold]")
    markets = fetch_markets(max_markets=args.top * 3)
    console.print("[bold]Fetching Metaculus questions and matching…[/bold]")
    comparisons = compare_markets(markets, max_meta_questions=500)

    if not comparisons:
        console.print("[yellow]No matches found between Polymarket and Metaculus.[/yellow]")
        return

    tbl = Table(
        title="Polymarket vs Metaculus",
        box=box.ROUNDED,
        header_style="bold magenta",
        show_lines=True,
    )
    tbl.add_column("Polymarket Question", max_width=40, no_wrap=True)
    tbl.add_column("Metaculus Match",     max_width=40, no_wrap=True)
    tbl.add_column("PM %",  justify="right")
    tbl.add_column("MC %",  justify="right")
    tbl.add_column("Δ pp",  justify="right")
    tbl.add_column("Sim",   justify="right")
    tbl.add_column("Flag")

    for c in comparisons[: args.top]:
        delta_color = "red" if abs(c.delta_pp) > config.MISPRICE_THRESHOLD else "white"
        flag = "[red]MISPRICE[/red]" if c.flagged else "—"
        tbl.add_row(
            _truncate(c.poly_question, 40),
            _truncate(c.meta_question, 40),
            f"{c.poly_yes_pct:.1f}%",
            f"{c.meta_community_pct:.1f}%",
            f"[{delta_color}]{c.delta_pp:+.1f}[/{delta_color}]",
            str(c.similarity),
            flag,
        )

    console.print(tbl)
    flagged = sum(1 for c in comparisons if c.flagged)
    console.print(
        f"[dim]Showing {min(args.top, len(comparisons))} of {len(comparisons)} matches · "
        f"[red]{flagged} flagged[/red] as potential mispricing[/dim]"
    )


# ---------------------------------------------------------------------------
# Commands — portfolio tracker
# ---------------------------------------------------------------------------

def cmd_add_bet(args: argparse.Namespace) -> None:
    tracker.init_db()
    console.print("[bold]Add a new bet[/bold]")
    question     = Prompt.ask("Market question")
    condition_id = Prompt.ask("Condition ID (optional, press Enter to skip)", default="")
    side         = Prompt.ask("Side", choices=["YES", "NO"]).upper()
    entry_price  = FloatPrompt.ask("Entry price (0-1, e.g. 0.65)")
    amount       = FloatPrompt.ask("Amount (USDC)")

    if not (0 < entry_price < 1):
        console.print("[red]Entry price must be between 0 and 1.[/red]")
        return
    if amount <= 0:
        console.print("[red]Amount must be positive.[/red]")
        return

    bet = tracker.add_bet(question, side, entry_price, amount, condition_id)
    console.print(f"[green]Bet #{bet.id} added.[/green]")


def cmd_update_bet(args: argparse.Namespace) -> None:
    tracker.init_db()
    try:
        bet = tracker.get_bet(args.bet_id)
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        return

    console.print(f"Updating bet #{args.bet_id}: {bet.market_question[:60]}")
    raw_price = Prompt.ask("New current price (Enter to skip)", default="")
    new_price  = float(raw_price) if raw_price else None

    status = Prompt.ask("New status", choices=["open", "resolved", "skip"], default="skip")
    if status == "skip":
        status = None

    resolved_price = None
    if status == "resolved":
        rp = Prompt.ask("Resolved price (1.0=win, 0.0=loss)", default="")
        resolved_price = float(rp) if rp else None

    tracker.update_bet(args.bet_id, current_price=new_price, status=status, resolved_price=resolved_price)
    console.print(f"[green]Bet #{args.bet_id} updated.[/green]")


def cmd_show_pnl(args: argparse.Namespace) -> None:
    tracker.init_db()
    bets    = tracker.list_bets()
    summary = tracker.portfolio_summary()

    if not bets:
        console.print("[yellow]No bets tracked yet. Use 'add-bet' to add one.[/yellow]")
        return

    tbl = Table(title="Portfolio", box=box.ROUNDED, header_style="bold magenta")
    tbl.add_column("ID",      justify="right", width=4)
    tbl.add_column("Question", max_width=45, no_wrap=True)
    tbl.add_column("Side",    justify="center")
    tbl.add_column("Entry",   justify="right")
    tbl.add_column("Current", justify="right")
    tbl.add_column("Amount",  justify="right")
    tbl.add_column("P&L",     justify="right")
    tbl.add_column("P&L%",    justify="right")
    tbl.add_column("Status")

    for b in bets:
        pnl_color  = "green" if b.pnl >= 0 else "red"
        side_color = "green" if b.side == "YES" else "red"
        tbl.add_row(
            str(b.id),
            _truncate(b.market_question, 45),
            f"[{side_color}]{b.side}[/{side_color}]",
            f"{b.entry_price:.3f}",
            f"{b.current_price:.3f}",
            f"${b.amount_usdc:.2f}",
            f"[{pnl_color}]${b.pnl:+.2f}[/{pnl_color}]",
            f"[{pnl_color}]{b.pnl_pct:+.1f}%[/{pnl_color}]",
            b.status,
        )

    console.print(tbl)

    pnl_color = "green" if summary["total_pnl"] >= 0 else "red"
    console.print(
        Panel(
            f"Bets: {summary['total_bets']} "
            f"({summary['open_bets']} open, {summary['resolved_bets']} resolved)\n"
            f"Invested: [cyan]${summary['invested_usdc']:.2f}[/cyan]\n"
            f"Open P&L:     [{pnl_color}]${summary['open_pnl']:+.2f}[/{pnl_color}]\n"
            f"Realised P&L: [{pnl_color}]${summary['realised_pnl']:+.2f}[/{pnl_color}]\n"
            f"Total P&L:    [{pnl_color}]${summary['total_pnl']:+.2f}[/{pnl_color}]",
            title="Portfolio Summary",
            border_style="blue",
        )
    )


# ---------------------------------------------------------------------------
# Command — watch daemon
# ---------------------------------------------------------------------------

def cmd_watch(args: argparse.Namespace) -> None:
    """Entry point: bridges sync CLI into async watcher loop."""
    try:
        asyncio.run(_async_watch(args))
    except KeyboardInterrupt:
        pass  # clean exit; shutdown message already sent inside _async_watch


async def _async_watch(args: argparse.Namespace) -> None:
    """
    Async watcher loop.

    - Runs an initial analysis immediately on startup.
    - APScheduler fires hourly_job every `interval` minutes thereafter.
    - APScheduler fires daily_summary_job at 14:00 UTC (= 9:00 AM Colombia UTC-5).
    - rich.live shows a live countdown to the next run.
    - Ctrl+C triggers graceful shutdown: sends Telegram message, stops scheduler.
    """
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from polymarket.notifier import Notifier
    from polymarket.watcher import (
        init_watch_db, get_last_run, save_run,
        find_alerts, alerts_sent_today,
    )

    interval_minutes: int = args.interval
    notifier = Notifier()

    init_watch_db()
    tracker.init_db()

    # Shared mutable state (all accessed only from the event loop — no locks needed)
    state: dict = {
        "next_run":          datetime.now(timezone.utc) + timedelta(minutes=interval_minutes),
        "last_run_at":       None,
        "markets_analyzed":  0,
        "alerts_this_run":   0,
        "alerts_today":      alerts_sent_today(),
        "top_market":        None,
        "run_count":         0,
        "last_error":        None,
    }

    # -----------------------------------------------------------------------
    # Hourly job
    # -----------------------------------------------------------------------

    async def hourly_job() -> None:
        try:
            console.log("[dim]Watcher: fetching markets…[/dim]")
            markets = fetch_markets(
                max_markets=config.MAX_MARKETS,
                force_refresh=True,
            )
            analyzed = analyze_markets(markets, fetch_books=True)
            top20    = analyzed[:20]

            prev_run = get_last_run()
            alerts   = find_alerts(top20, prev_run)
            alerted_ids = {m.condition_id for m, _ in alerts}
            save_run(top20, alerted_ids)

            if alerts:
                await notifier.send_alerts(alerts)
                console.log(
                    f"[green]Watcher: {len(alerts)} alert(s) sent via Telegram[/green]"
                )

            state["markets_analyzed"]  = len(markets)
            state["alerts_this_run"]   = len(alerts)
            state["alerts_today"]      = alerts_sent_today()
            state["last_run_at"]       = datetime.now(timezone.utc)
            state["top_market"]        = top20[0] if top20 else None
            state["run_count"]        += 1
            state["last_error"]        = None
            state["next_run"]          = datetime.now(timezone.utc) + timedelta(
                minutes=interval_minutes
            )
        except Exception as exc:
            state["last_error"] = str(exc)
            logging.getLogger(__name__).error(
                "Hourly watcher job failed: %s", exc, exc_info=True
            )

    # -----------------------------------------------------------------------
    # Daily summary job  (14:00 UTC = 9:00 AM Colombia)
    # -----------------------------------------------------------------------

    async def daily_summary_job() -> None:
        try:
            portfolio = tracker.portfolio_summary()
            await notifier.send_daily_summary(
                markets_analyzed=state["markets_analyzed"],
                alerts_today=alerts_sent_today(),
                top_market=state["top_market"],
                portfolio_summary=portfolio,
            )
            console.log("[dim]Watcher: daily summary sent[/dim]")
        except Exception as exc:
            logging.getLogger(__name__).error(
                "Daily summary job failed: %s", exc, exc_info=True
            )

    # -----------------------------------------------------------------------
    # Scheduler setup
    # -----------------------------------------------------------------------

    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        hourly_job,
        trigger="interval",
        minutes=interval_minutes,
        id="hourly",
        # first run happens manually below; scheduler fires subsequent runs
        next_run_time=datetime.now(timezone.utc) + timedelta(minutes=interval_minutes),
    )
    scheduler.add_job(
        daily_summary_job,
        trigger="cron",
        hour=14,
        minute=0,
        id="daily",
    )
    scheduler.start()

    # Send startup notification and run first analysis immediately
    await notifier.send_startup()
    console.print(
        Panel(
            f"[bold green]Polymarket Watcher iniciado[/bold green]\n"
            f"Intervalo: cada [cyan]{interval_minutes}[/cyan] minutos\n"
            f"Resumen diario: 9:00 AM Colombia (14:00 UTC)\n"
            f"Notificaciones Telegram: "
            + ("[green]activas[/green]" if notifier.available else "[yellow]desactivadas[/yellow]"),
            border_style="green",
        )
    )

    console.print("[bold]Ejecutando análisis inicial…[/bold]")
    await hourly_job()

    # -----------------------------------------------------------------------
    # Live countdown display
    # -----------------------------------------------------------------------

    def _make_status_panel() -> Panel:
        remaining = max(
            0.0,
            (state["next_run"] - datetime.now(timezone.utc)).total_seconds(),
        )
        mins, secs = divmod(int(remaining), 60)
        last_str = (
            state["last_run_at"].strftime("%Y-%m-%d %H:%M UTC")
            if state["last_run_at"]
            else "—"
        )
        top_q = (
            _truncate(state["top_market"].question, 50)
            if state["top_market"]
            else "—"
        )
        error_line = (
            f"\n[red]Último error: {state['last_error'][:60]}[/red]"
            if state["last_error"]
            else ""
        )

        body = (
            f"[bold]Próxima revisión en:[/bold] [cyan]{mins:02d}:{secs:02d}[/cyan]\n"
            f"Última revisión   : [dim]{last_str}[/dim]\n"
            f"Mercados analizados: {state['markets_analyzed']}\n"
            f"Alertas esta run  : [yellow]{state['alerts_this_run']}[/yellow]   "
            f"Hoy: [yellow]{state['alerts_today']}[/yellow]\n"
            f"Top mercado       : [dim]{top_q}[/dim]"
            + error_line
            + "\n\n[dim]Ctrl+C para detener[/dim]"
        )
        return Panel(
            body,
            title="[bold green]🟢 Polymarket Watcher[/bold green]",
            border_style="green",
        )

    with Live(_make_status_panel(), console=console, refresh_per_second=2) as live:
        try:
            while True:
                await asyncio.sleep(1)
                live.update(_make_status_panel())
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass

    # -----------------------------------------------------------------------
    # Graceful shutdown
    # -----------------------------------------------------------------------
    scheduler.shutdown(wait=False)
    await notifier.send_shutdown()
    console.print("[bold red]Watcher detenido.[/bold red]")


# ---------------------------------------------------------------------------
# Command — test-notify
# ---------------------------------------------------------------------------

def cmd_test_notify(args: argparse.Namespace) -> None:
    """Send a test alert to confirm Telegram is wired up correctly."""

    async def _run() -> None:
        from polymarket.notifier import Notifier
        notifier = Notifier()

        if not notifier.available:
            console.print(
                "[yellow]TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID no configurados.[/yellow]\n"
                "Copia .env.example → .env y completa los valores de Telegram."
            )
            return

        console.print("[bold]Enviando alerta de prueba…[/bold]")
        ok = await notifier.send_test()
        if ok:
            console.print("[green]Mensaje enviado correctamente. Revisa Telegram.[/green]")
        else:
            console.print("[red]Falló el envío. Revisa el token y chat_id en .env[/red]")

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="polymarket-analyst",
        description="Polymarket inefficiency analysis tool",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # list
    p_list = sub.add_parser("list", help="List active markets with optional filters")
    p_list.add_argument("--category", "-c", default=None)
    p_list.add_argument(
        "--min-volume", "-v", type=float, default=config.MIN_VOLUME,
        help=f"Min 24h volume USDC (default: {config.MIN_VOLUME})",
    )

    # analyze
    p_analyze = sub.add_parser("analyze", help="Top markets by value score")
    p_analyze.add_argument("--top", "-n", type=int, default=20)
    p_analyze.add_argument(
        "--fetch-books", action="store_true",
        help="Fetch orderbooks for liquidity analysis (slower)",
    )

    # search
    p_search = sub.add_parser("search", help="Keyword search across market questions")
    p_search.add_argument(
        "--query", "-q", required=True,
        help='Search term; use OR for alternatives: "bitcoin OR ethereum"',
    )

    # market deep dive
    p_market = sub.add_parser("market", help="Deep dive on a single market")
    p_market.add_argument("condition_id")

    # compare vs Metaculus
    p_compare = sub.add_parser("compare", help="Polymarket vs Metaculus comparison")
    p_compare.add_argument("--top", "-n", type=int, default=20)

    # watch daemon
    p_watch = sub.add_parser(
        "watch",
        help="Hourly watcher daemon with Telegram alerts and rich live countdown",
    )
    p_watch.add_argument(
        "--interval", "-i", type=int, default=60,
        help="Minutes between analysis runs (default: 60)",
    )

    # test-notify
    sub.add_parser("test-notify", help="Send a test Telegram alert and exit")

    # portfolio
    sub.add_parser("add-bet",    help="Add a manual bet to the portfolio tracker")
    p_update = sub.add_parser("update-bet", help="Update price or status of a bet")
    p_update.add_argument("bet_id", type=int)
    sub.add_parser("show-pnl",   help="Show portfolio P&L table")

    return parser


def main() -> None:
    parser = build_parser()
    args   = parser.parse_args()

    dispatch = {
        "list":        cmd_list,
        "analyze":     cmd_analyze,
        "search":      cmd_search,
        "market":      cmd_market,
        "compare":     cmd_compare,
        "watch":       cmd_watch,
        "test-notify": cmd_test_notify,
        "add-bet":     cmd_add_bet,
        "update-bet":  cmd_update_bet,
        "show-pnl":    cmd_show_pnl,
    }

    try:
        dispatch[args.command](args)
    except KeyboardInterrupt:
        console.print("\n[dim]Interrupted.[/dim]")
        sys.exit(0)
    except Exception as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        raise


if __name__ == "__main__":
    main()
