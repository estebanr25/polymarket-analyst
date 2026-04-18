"""
Market fetcher — pulls active markets from Polymarket Gamma API and CLOB.
Results are cached in-memory for CACHE_TTL seconds.
"""

from __future__ import annotations

import json
import time
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import config

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# HTTP session with retry / backoff
# ---------------------------------------------------------------------------

def _build_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=config.MAX_RETRIES,
        backoff_factor=config.BACKOFF_FACTOR,
        status_forcelist=[429, 500, 502, 503, 504],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"Accept": "application/json", "User-Agent": "polymarket-analyst/1.0"})
    return session


_SESSION = _build_session()


def _get(url: str, params: dict | None = None, timeout: int = 15) -> Any:
    """GET with rate-limit awareness and exponential backoff."""
    for attempt in range(1, config.MAX_RETRIES + 1):
        try:
            resp = _SESSION.get(url, params=params, timeout=timeout)
            if resp.status_code == 429:
                wait = config.BACKOFF_FACTOR ** attempt
                logger.warning("Rate limited (429). Waiting %.1fs before retry %d.", wait, attempt)
                time.sleep(wait)
                continue
            if resp.status_code == 401:
                raise PermissionError(f"API endpoint requires authentication: {url}")
            resp.raise_for_status()
            return resp.json()
        except (PermissionError, requests.exceptions.HTTPError):
            raise
        except requests.exceptions.RequestException as exc:
            if attempt == config.MAX_RETRIES:
                raise
            wait = config.BACKOFF_FACTOR ** attempt
            logger.warning("Request failed (%s). Retry %d in %.1fs.", exc, attempt, wait)
            time.sleep(wait)
    return None


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class Market:
    condition_id: str
    question: str
    category: str
    yes_price: float           # best ask for YES token (0-1)
    no_price: float            # implied NO price
    volume_24h: float          # USDC
    volume_total: float        # USDC
    end_date: datetime | None
    url: str
    token_ids: list[str] = field(default_factory=list)
    description: str = ""
    # filled in by analyzer
    value_score: float = 0.0
    liquidity_flag: bool = False
    spread_anomaly: bool = False
    longshot: bool = False
    momentum: bool = False


# ---------------------------------------------------------------------------
# In-memory cache
# ---------------------------------------------------------------------------

_cache: list[Market] = []
_cache_ts: float = 0.0


def _is_cache_valid() -> bool:
    return bool(_cache) and (time.time() - _cache_ts) < config.CACHE_TTL


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

def _parse_end_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _parse_token_ids(raw: Any) -> list[str]:
    """
    clobTokenIds comes as a JSON-encoded string from Gamma API: '["id1","id2"]'
    or occasionally as a plain list.
    """
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(t) for t in raw]
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(t) for t in parsed]
        except (json.JSONDecodeError, ValueError):
            pass
    return []


def _extract_prices(market_json: dict) -> tuple[float, float]:
    """
    Prefer bestAsk/bestBid for YES price.
    Fall back to outcomePrices[0] (Gamma API format).
    """
    # bestAsk is the current ask for the YES token — most accurate price
    best_ask = market_json.get("bestAsk")
    if best_ask is not None:
        try:
            yes_p = float(best_ask)
            if 0 < yes_p < 1:
                no_p = round(1.0 - yes_p, 4)
                return yes_p, no_p
        except (ValueError, TypeError):
            pass

    # outcomePrices: JSON-encoded list ["0.6","0.4"]
    outcome_prices = market_json.get("outcomePrices")
    if outcome_prices:
        try:
            prices = json.loads(outcome_prices) if isinstance(outcome_prices, str) else outcome_prices
            yes_p = float(prices[0])
            no_p = float(prices[1]) if len(prices) > 1 else round(1.0 - yes_p, 4)
            if 0 <= yes_p <= 1:
                return yes_p, no_p
        except (ValueError, IndexError, TypeError, json.JSONDecodeError):
            pass

    # lastTradePrice as last resort
    ltp = market_json.get("lastTradePrice")
    if ltp is not None:
        try:
            yes_p = float(ltp)
            if 0 < yes_p < 1:
                return yes_p, round(1.0 - yes_p, 4)
        except (ValueError, TypeError):
            pass

    return 0.5, 0.5


def _extract_category(market_json: dict) -> str:
    """
    Gamma API doesn't expose a 'category' field at market level.
    We infer it from the parent event's ticker or title keywords.
    """
    # Check events list for clues
    events = market_json.get("events") or []
    for event in events:
        ticker = event.get("ticker", "")
        title = event.get("title", "").lower()
        # Simple keyword heuristics
        for keyword, cat in (
            ("politic", "politics"), ("election", "politics"), ("trump", "politics"),
            ("president", "politics"), ("congress", "politics"), ("senate", "politics"),
            ("bitcoin", "crypto"), ("crypto", "crypto"), ("eth", "crypto"),
            ("nba", "sports"), ("nfl", "sports"), ("mlb", "sports"), ("soccer", "sports"),
            ("sport", "sports"), ("champion", "sports"), ("world cup", "sports"),
            ("science", "science"), ("climate", "science"), ("ai ", "science"),
            ("fed ", "economics"), ("gdp", "economics"), ("rate", "economics"),
            ("inflation", "economics"), ("recession", "economics"),
        ):
            if keyword in ticker.lower() or keyword in title:
                return cat

    # Fall back to groupItemTitle
    git = market_json.get("groupItemTitle") or ""
    return git.lower() if git else "other"


def _gamma_to_market(m: dict) -> Market | None:
    """Convert a raw Gamma API market dict to a Market dataclass."""
    condition_id = m.get("conditionId") or m.get("condition_id") or ""
    if not condition_id:
        return None

    question = m.get("question", "").strip()
    if not question:
        return None

    # Skip non-active / closed
    if not m.get("active", True):
        return None
    if m.get("closed", False):
        return None
    if m.get("archived", False):
        return None

    yes_p, no_p = _extract_prices(m)

    volume_24h = 0.0
    for key in ("volume24hr", "volume_24h", "volume24Hours", "oneDayVolume"):
        v = m.get(key)
        if v is not None:
            try:
                volume_24h = float(v)
                break
            except (ValueError, TypeError):
                pass

    volume_total = 0.0
    for key in ("volumeNum", "volume", "totalVolume"):
        v = m.get(key)
        if v is not None:
            try:
                volume_total = float(v)
                break
            except (ValueError, TypeError):
                pass

    raw_end = m.get("endDateIso") or m.get("endDate") or m.get("end_date")
    end_date = _parse_end_date(raw_end)

    # Build URL from event slug if available, otherwise market slug
    events = m.get("events") or []
    event_slug = events[0].get("slug") if events else None
    market_slug = m.get("slug") or ""
    slug = event_slug or market_slug
    url = f"https://polymarket.com/event/{slug}" if slug else ""

    category = _extract_category(m)
    token_ids = _parse_token_ids(m.get("clobTokenIds"))

    return Market(
        condition_id=condition_id,
        question=question,
        category=category,
        yes_price=yes_p,
        no_price=no_p,
        volume_24h=volume_24h,
        volume_total=volume_total,
        end_date=end_date,
        url=url,
        token_ids=token_ids,
        description=m.get("description", ""),
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def fetch_markets(
    *,
    category: str | None = None,
    min_volume: float | None = None,
    keyword: str | None = None,
    end_before: datetime | None = None,
    end_after: datetime | None = None,
    max_markets: int | None = None,
    force_refresh: bool = False,
) -> list[Market]:
    """
    Fetch active markets from the Gamma API with optional filters.

    Parameters
    ----------
    category:      case-insensitive category substring filter
    min_volume:    minimum 24h volume in USDC
    keyword:       search term matched against question text (supports OR)
    end_before:    only markets ending before this datetime
    end_after:     only markets ending after this datetime
    max_markets:   cap on markets to return (before filtering)
    force_refresh: bypass in-memory cache
    """
    global _cache, _cache_ts

    if not force_refresh and _is_cache_valid():
        raw = _cache
    else:
        raw = _fetch_all_gamma(max_markets or config.MAX_MARKETS)
        _cache = raw
        _cache_ts = time.time()

    markets = list(raw)

    # --- apply filters ---
    effective_min_vol = min_volume if min_volume is not None else config.MIN_VOLUME
    if effective_min_vol > 0:
        markets = [m for m in markets if m.volume_24h >= effective_min_vol]

    effective_categories: list[str] = []
    if category:
        effective_categories = [category.lower()]
    elif config.CATEGORIES:
        effective_categories = config.CATEGORIES

    if effective_categories:
        markets = [
            m for m in markets
            if any(cat in m.category for cat in effective_categories)
        ]

    if keyword:
        kw = keyword.lower()
        terms = [t.strip() for t in kw.replace(" or ", "|").split("|")]
        markets = [m for m in markets if any(t in m.question.lower() for t in terms)]

    if end_before:
        markets = [m for m in markets if m.end_date and m.end_date <= end_before]

    if end_after:
        markets = [m for m in markets if m.end_date and m.end_date >= end_after]

    return markets


def _fetch_all_gamma(max_markets: int) -> list[Market]:
    """Page through Gamma API collecting up to max_markets active markets."""
    markets: list[Market] = []
    limit = min(100, max_markets)
    offset = 0

    while len(markets) < max_markets:
        params = {
            "active": "true",
            "closed": "false",
            "limit": limit,
            "offset": offset,
        }
        logger.info("Fetching Gamma markets offset=%d limit=%d", offset, limit)
        data = _get(config.GAMMA_API_URL, params=params)

        if not data:
            break

        # Gamma returns a list directly
        if isinstance(data, list):
            batch = data
        elif isinstance(data, dict):
            batch = data.get("markets") or data.get("results") or []
        else:
            break

        if not batch:
            break

        for raw in batch:
            m = _gamma_to_market(raw)
            if m:
                markets.append(m)

        if len(batch) < limit:
            break  # last page

        offset += limit
        time.sleep(config.REFRESH_INTERVAL)

    logger.info("Fetched %d active markets total.", len(markets))
    return markets[:max_markets]


def fetch_orderbook(token_id: str) -> dict:
    """Fetch L2 orderbook for a token from the CLOB."""
    url = f"{config.CLOB_API_URL}/book"
    return _get(url, params={"token_id": token_id}) or {}


def fetch_trades(condition_id: str, limit: int = 50) -> list[dict]:
    """
    Fetch recent trades for a market.
    The CLOB /trades endpoint requires API key auth; we fall back to
    the Gamma API's trade history which is public.
    """
    # Try Gamma-hosted trade history (public)
    gamma_url = f"https://gamma-api.polymarket.com/trades"
    try:
        data = _get(gamma_url, params={"market": condition_id, "limit": limit})
        if isinstance(data, list) and data:
            return data
        if isinstance(data, dict):
            results = data.get("trades") or data.get("results") or []
            if results:
                return results
    except Exception as exc:
        logger.debug("Gamma trades fetch failed: %s", exc)

    # Fallback: CLOB /trades (may require auth)
    try:
        clob_url = f"{config.CLOB_API_URL}/trades"
        data = _get(clob_url, params={"market": condition_id, "limit": limit})
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return data.get("trades") or data.get("results") or []
    except PermissionError:
        logger.debug("CLOB trades endpoint requires auth, skipping.")
    except Exception as exc:
        logger.debug("CLOB trades fetch failed: %s", exc)

    return []
