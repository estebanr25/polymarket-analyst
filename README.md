# Polymarket Analyst

A CLI tool for identifying potentially mispriced or inefficient markets on
Polymarket. Uses live Polymarket data and cross-references with Metaculus
community forecasts to surface trading opportunities for manual review.

> **Disclaimer:** This tool is for analytical and educational purposes only.
> It does not constitute financial advice. Prediction markets involve real
> financial risk. Always do your own research before placing any bets.

---

## Setup

### 1. Install Python dependencies

Requires Python 3.11+.

```bash
cd polymarket-analyst
pip install -r requirements.txt
```

### 2. Configure environment

```bash
cp .env.example .env
# Edit .env to adjust filters and thresholds
```

Key settings in `.env`:

| Variable | Default | Description |
|---|---|---|
| `MIN_VOLUME` | 500 | Minimum 24h USDC volume to show a market |
| `CATEGORIES` | (all) | Comma-separated category filters |
| `MAX_MARKETS` | 200 | Max markets to fetch per run |
| `REFRESH_INTERVAL` | 2 | Seconds between API calls (min 2) |
| `CACHE_TTL` | 60 | Seconds to cache market list |
| `MISPRICE_THRESHOLD` | 10 | Min pp delta to flag Polymarket vs Metaculus |

---

## CLI Commands

### `list` — Browse active markets

```bash
python main.py list
python main.py list --category politics
python main.py list --category crypto --min-volume 5000
```

Shows a table of active markets with YES/NO prices, 24h volume, end date,
value score, and anomaly flags.

### `analyze` — Top markets by value score

```bash
python main.py analyze
python main.py analyze --top 30
python main.py analyze --top 20 --fetch-books   # also fetches orderbook depth (slower)
```

Sorts all fetched markets by absolute value score (deviation from category
base rate) and shows the top N. Useful for quickly spotting markets the crowd
may have mis-priced relative to the historical average for that category.

### `search` — Keyword search

```bash
python main.py search --query "bitcoin"
python main.py search --query "jesus OR religion OR prophecy"
python main.py search --query "Fed rate"
```

Supports OR logic for multi-term searches. Returns all matching active
markets with full analysis.

### `market` — Deep dive on one market

```bash
python main.py market 0x1234...abcd
```

Shows detailed information for a single market identified by its `condition_id`:
- Current prices and volume
- Orderbook depth (YES and NO sides)
- Recent trades
- All anomaly flags

### `compare` — Polymarket vs Metaculus

```bash
python main.py compare
python main.py compare --top 30
```

Fetches Metaculus community forecasts, fuzzy-matches them to Polymarket
questions, and shows markets where the two disagree by more than
`MISPRICE_THRESHOLD` percentage points. These are the most interesting
candidates for further research.

### Portfolio Tracker

#### Add a bet

```bash
python main.py add-bet
```

Interactive prompts for question, side (YES/NO), entry price, and amount.

#### Update a bet

```bash
python main.py update-bet 3
```

Update the current market price or mark a bet as resolved.

#### Show P&L

```bash
python main.py show-pnl
```

Displays all bets with unrealised/realised P&L, plus a portfolio summary.

---

## Value Score Explained

The **Value Score** is a simple signal measured in percentage points:

```
value_score = (category_base_rate - yes_price) × 100
```

- **Positive score** → YES is priced *below* the historical base rate for
  that category. The market might be under-valuing the YES outcome.
- **Negative score** → YES is priced *above* the base rate. The market
  might be over-valuing YES (i.e., NO looks cheap).
- **Larger magnitude** → larger deviation from expectations.

**Base rates by category** (rough historical resolution rates):

| Category | Base Rate |
|---|---|
| Politics | 45% |
| Sports | 50% |
| Crypto | 50% |
| Science | 60% |
| Economics | 50% |
| Pop Culture | 55% |
| Default | 50% |

These are intentionally simple priors. The value score is a first-pass signal
to identify markets worth investigating further — not a trading model.

## Anomaly Flags

| Flag | Meaning |
|---|---|
| `SPREAD` | YES + NO prices don't sum to ~1.0 (>5pp gap) |
| `LONG` | YES price < 5¢ — near-impossible event |
| `THIN` | Top-5 orderbook levels total < $500 USDC — small trade moves price |
| `MOM` | 24h volume > 30% of total volume — recent activity spike |

---

## API Sources

- **Polymarket Gamma API** — `https://gamma-api.polymarket.com/markets`
- **Polymarket CLOB API** — `https://clob.polymarket.com`
- **Metaculus API** — `https://www.metaculus.com/api2/questions/`

All calls include automatic retry (3 attempts, exponential backoff) and
rate-limit handling.
