"""
External probability comparison — Polymarket vs Metaculus.

Fuzzy-matches Polymarket questions to Metaculus questions and surfaces
markets where the two forecasting communities disagree by > MISPRICE_THRESHOLD pp.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from thefuzz import fuzz

from polymarket.fetcher import Market, _get
import config

logger = logging.getLogger(__name__)

METACULUS_PAGE_LIMIT = 100  # questions per page


@dataclass
class Comparison:
    poly_question: str
    meta_question: str
    poly_yes_pct: float        # Polymarket YES price as percentage
    meta_community_pct: float  # Metaculus community prediction as percentage
    delta_pp: float            # poly - meta (percentage points)
    poly_url: str
    meta_url: str
    similarity: int            # fuzzy match score 0-100
    flagged: bool              # True if |delta| > MISPRICE_THRESHOLD


# ---------------------------------------------------------------------------
# Metaculus fetcher
# ---------------------------------------------------------------------------

def _fetch_metaculus_questions(max_questions: int = 500) -> list[dict]:
    """Page through Metaculus API and collect open binary questions."""
    questions: list[dict] = []
    url = config.METACULUS_API_URL
    params: dict = {
        "format": "json",
        "type": "binary",
        "status": "open",
        "limit": METACULUS_PAGE_LIMIT,
        "offset": 0,
    }

    while len(questions) < max_questions:
        logger.info("Fetching Metaculus questions offset=%d", params["offset"])
        try:
            data = _get(url, params=params)
        except Exception as exc:
            logger.warning("Metaculus fetch failed: %s", exc)
            break

        if not data:
            break

        results = data.get("results") or []
        questions.extend(results)

        if not data.get("next"):
            break

        params["offset"] += METACULUS_PAGE_LIMIT
        time.sleep(config.REFRESH_INTERVAL)

    return questions[:max_questions]


def _meta_community_pct(q: dict) -> float | None:
    """Extract community forecast percentage from a Metaculus question."""
    # Community prediction may live in different fields depending on question type
    cp = (
        q.get("community_prediction")
        or q.get("cp_reveal_time")
        or {}
    )
    if isinstance(cp, dict):
        val = cp.get("full") or cp.get("q2") or cp.get("mean")
        if val is not None:
            try:
                return float(val) * 100
            except (ValueError, TypeError):
                pass

    # Newer API structure
    pred = q.get("question", {})
    if isinstance(pred, dict):
        agg = pred.get("aggregations", {})
        recency = agg.get("recency_weighted", {}) or agg.get("metaculus_prediction", {})
        history = recency.get("history") or []
        if history:
            latest = history[-1]
            means = latest.get("means") or []
            if means:
                try:
                    return float(means[0]) * 100
                except (ValueError, TypeError):
                    pass
        center = recency.get("center") or recency.get("q2")
        if center is not None:
            try:
                return float(center) * 100
            except (ValueError, TypeError):
                pass

    return None


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def _best_match(
    poly_q: str,
    meta_questions: list[dict],
    min_score: int = 55,
) -> tuple[dict, int] | None:
    """Find the best fuzzy-matching Metaculus question for a Polymarket question."""
    best_score = 0
    best_q: dict | None = None

    for mq in meta_questions:
        title = mq.get("title") or mq.get("question", {}).get("title", "")
        score = max(
            fuzz.token_sort_ratio(poly_q.lower(), title.lower()),
            fuzz.partial_ratio(poly_q.lower(), title.lower()),
        )
        if score > best_score:
            best_score = score
            best_q = mq

    if best_q and best_score >= min_score:
        return best_q, best_score
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def compare_markets(
    poly_markets: list[Market],
    max_meta_questions: int = 500,
) -> list[Comparison]:
    """
    For each Polymarket market, find the closest Metaculus question and
    return a Comparison object. Markets with no match are skipped.
    """
    logger.info("Loading Metaculus questions for comparison…")
    try:
        meta_qs = _fetch_metaculus_questions(max_meta_questions)
    except Exception as exc:
        logger.error("Could not load Metaculus data: %s", exc)
        return []

    logger.info("Loaded %d Metaculus questions. Matching…", len(meta_qs))

    comparisons: list[Comparison] = []
    for market in poly_markets:
        match = _best_match(market.question, meta_qs)
        if not match:
            continue

        mq, score = match
        meta_pct = _meta_community_pct(mq)
        if meta_pct is None:
            continue

        poly_pct = market.yes_price * 100
        delta = round(poly_pct - meta_pct, 1)
        meta_slug = mq.get("page_url") or mq.get("url") or f"https://www.metaculus.com/questions/{mq.get('id', '')}/"

        comparisons.append(
            Comparison(
                poly_question=market.question,
                meta_question=mq.get("title") or mq.get("question", {}).get("title", ""),
                poly_yes_pct=round(poly_pct, 1),
                meta_community_pct=round(meta_pct, 1),
                delta_pp=delta,
                poly_url=market.url,
                meta_url=meta_slug,
                similarity=score,
                flagged=abs(delta) > config.MISPRICE_THRESHOLD,
            )
        )

    # Sort by absolute delta descending (biggest disagreements first)
    comparisons.sort(key=lambda c: abs(c.delta_pp), reverse=True)
    return comparisons
