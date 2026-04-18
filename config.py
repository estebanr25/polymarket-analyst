import os
from dotenv import load_dotenv

load_dotenv()

# API endpoints
GAMMA_API_URL = "https://gamma-api.polymarket.com/markets"
CLOB_API_URL = "https://clob.polymarket.com"
METACULUS_API_URL = "https://www.metaculus.com/api2/questions/"

# Filters
MIN_VOLUME: float = float(os.getenv("MIN_VOLUME", "500"))
CATEGORIES: list[str] = [
    c.strip().lower()
    for c in os.getenv("CATEGORIES", "").split(",")
    if c.strip()
]
MAX_MARKETS: int = int(os.getenv("MAX_MARKETS", "200"))

# Timing
REFRESH_INTERVAL: float = max(2.0, float(os.getenv("REFRESH_INTERVAL", "2")))
CACHE_TTL: int = int(os.getenv("CACHE_TTL", "60"))

# Analysis
MISPRICE_THRESHOLD: float = float(os.getenv("MISPRICE_THRESHOLD", "10"))

# Retry settings
MAX_RETRIES = 3
BACKOFF_FACTOR = 2.0  # seconds — doubles each retry

# Value score: approximate base rates by category (fraction 0-1)
# Used as a naive prior when computing deviation from market price.
# Sources: rough historical resolution rates from prediction market research.
CATEGORY_BASE_RATES: dict[str, float] = {
    "politics": 0.45,
    "sports": 0.50,
    "crypto": 0.50,
    "science": 0.60,
    "pop culture": 0.55,
    "economics": 0.50,
    "world": 0.45,
    "default": 0.50,
}
