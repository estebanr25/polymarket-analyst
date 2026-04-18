"""
Market inefficiency detector.

Computes a "value score" for each market and flags various anomalies:
  - spread_anomaly : YES + NO prices don't sum to ~1.0
  - longshot       : YES < 5¢ on effectively impossible events
  - liquidity_flag : thin orderbook — small trade moves price significantly
  - momentum       : unusual recent trade volume spike
  - value_score    : deviation of YES price from category base rate (signed)
"""

from __future__ import annotations

import logging
from typing import Sequence

from polymarket.fetcher import Market, fetch_orderbook
import config

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Core scoring
# ---------------------------------------------------------------------------

def _category_base_rate(category: str) -> float:
    for cat, rate in config.CATEGORY_BASE_RATES.items():
        if cat in category.lower():
            return rate
    return config.CATEGORY_BASE_RATES["default"]


def _value_score(market: Market) -> float:
    """
    Value score = (base_rate - yes_price).

    Positive  → market is pricing YES *below* the naive base rate (YES looks cheap).
    Negative  → market is pricing YES *above* the naive base rate (NO looks cheap).
    Magnitude → how far from base rate in percentage points.

    This is intentionally simple — it's a signal to investigate, not a trading model.
    """
    base = _category_base_rate(market.category)
    return round((base - market.yes_price) * 100, 2)  # in percentage points


def _spread_anomaly(market: Market, tolerance: float = 0.05) -> bool:
    """Flag if YES + NO don't sum to 1 ± tolerance."""
    total = market.yes_price + market.no_price
    return abs(total - 1.0) > tolerance


def _longshot(market: Market, threshold: float = 0.05) -> bool:
    """Flag markets where YES < threshold (near-impossible events)."""
    return 0 < market.yes_price < threshold


def _momentum(market: Market, spike_ratio: float = 0.30) -> bool:
    """
    Flag if 24h volume is > spike_ratio * total volume.
    Indicates recent surge in trading activity.
    """
    if market.volume_total <= 0:
        return False
    ratio = market.volume_24h / market.volume_total
    return ratio > spike_ratio


# ---------------------------------------------------------------------------
# Orderbook depth analysis
# ---------------------------------------------------------------------------

def _analyze_orderbook(token_id: str) -> tuple[bool, float]:
    """
    Returns (liquidity_flag, depth_usdc).

    liquidity_flag=True  if the top-5 asks have < $500 USDC depth,
                         meaning a small trade could move price noticeably.
    depth_usdc           USDC available in top 5 price levels on ask side.
    """
    try:
        book = fetch_orderbook(token_id)
    except Exception as exc:
        logger.debug("Orderbook fetch failed for %s: %s", token_id, exc)
        return False, 0.0

    asks = book.get("asks") or book.get("ask") or []
    if not asks:
        return False, 0.0

    # Each ask: {"price": "0.62", "size": "120.5"}
    depth = 0.0
    for level in asks[:5]:
        try:
            p = float(level.get("price", 0))
            s = float(level.get("size", 0))
            depth += p * s  # USDC value
        except (ValueError, TypeError):
            continue

    thin = depth < 500.0
    return thin, round(depth, 2)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def analyze_markets(
    markets: Sequence[Market],
    *,
    fetch_books: bool = False,
) -> list[Market]:
    """
    Annotate each Market with inefficiency signals in-place and return sorted list.

    Parameters
    ----------
    markets:     iterable of Market objects (from fetcher)
    fetch_books: if True, hit the CLOB orderbook endpoint per market (slower)
    """
    for m in markets:
        m.value_score = _value_score(m)
        m.spread_anomaly = _spread_anomaly(m)
        m.longshot = _longshot(m)
        m.momentum = _momentum(m)

        if fetch_books and m.token_ids:
            # Use the YES token (index 0) for depth analysis
            m.liquidity_flag, _ = _analyze_orderbook(m.token_ids[0])

    # Sort by absolute value score descending (most deviated from base rate first)
    return sorted(markets, key=lambda m: abs(m.value_score), reverse=True)


def market_deep_dive(market: Market) -> dict:
    """
    Fetch and return full orderbook + depth stats for a single market.
    Returns a dict with 'yes_book', 'no_book', 'yes_depth', 'no_depth'.
    """
    result: dict = {
        "yes_book": {},
        "no_book": {},
        "yes_depth": 0.0,
        "no_depth": 0.0,
        "yes_thin": False,
        "no_thin": False,
    }

    if len(market.token_ids) >= 1:
        try:
            result["yes_book"] = fetch_orderbook(market.token_ids[0])
            result["yes_thin"], result["yes_depth"] = _analyze_orderbook(market.token_ids[0])
        except Exception as exc:
            logger.warning("YES orderbook fetch failed: %s", exc)

    if len(market.token_ids) >= 2:
        try:
            result["no_book"] = fetch_orderbook(market.token_ids[1])
            result["no_thin"], result["no_depth"] = _analyze_orderbook(market.token_ids[1])
        except Exception as exc:
            logger.warning("NO orderbook fetch failed: %s", exc)

    return result
