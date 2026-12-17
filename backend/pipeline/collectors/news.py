"""Recent news from yfinance (`Ticker.news`) and Google News RSS."""

import calendar
import logging
import re
import urllib.request
from datetime import UTC, date, datetime, time, timedelta
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import feedparser
import yfinance as yf
from pydantic import BaseModel

from pipeline.retry import network_retry

logger = logging.getLogger(__name__)

TITLE_SIMILARITY_THRESHOLD = 0.9
# Headlines sharing this share of their words are the same story from different outlets.
TITLE_WORD_OVERLAP_THRESHOLD = 0.8
US_MARKET_CLOSE = time(16, 0)
US_MARKET_TZ = ZoneInfo("America/New_York")
YAHOO_NEWS_COUNT = 20
GOOGLE_NEWS_URL = (
    "https://news.google.com/rss/search?q={query}+when:{days}d&hl=en-US&gl=US&ceid=US:en"
)
HTTP_TIMEOUT_SECONDS = 15
USER_AGENT = "Mozilla/5.0 (compatible; SignalForge/0.1; research prototype)"


class NewsArticle(BaseModel):
    title: str
    summary: str | None
    url: str
    source: str
    published_at: datetime


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def parse_yahoo_item(item: dict[str, Any]) -> NewsArticle | None:
    """Handle both the newer nested `content` format and the older flat one."""
    try:
        content = item.get("content")
        if isinstance(content, dict):
            url_info = content.get("canonicalUrl") or content.get("clickThroughUrl") or {}
            return NewsArticle(
                title=content["title"].strip(),
                summary=(content.get("summary") or None),
                url=url_info["url"],
                source=(content.get("provider") or {}).get("displayName") or "Yahoo Finance",
                published_at=_parse_iso(content["pubDate"]),
            )
        return NewsArticle(
            title=item["title"].strip(),
            summary=item.get("summary") or None,
            url=item["link"],
            source=item.get("publisher") or "Yahoo Finance",
            published_at=datetime.fromtimestamp(int(item["providerPublishTime"]), tz=UTC),
        )
    except (KeyError, TypeError, ValueError):
        logger.debug("Skipping unparseable Yahoo news item: %s", item.get("id"))
        return None


@network_retry
def fetch_yahoo_news(ticker: str) -> list[NewsArticle]:
    raw = yf.Ticker(ticker).get_news(count=YAHOO_NEWS_COUNT) or []
    return [article for item in raw if (article := parse_yahoo_item(item))]


def parse_google_entry(entry: Any) -> NewsArticle | None:
    try:
        source = (entry.get("source") or {}).get("title") or "Google News"
        title = entry["title"].strip()
        # Google appends " - Source" to every headline.
        suffix = f" - {source}"
        if title.endswith(suffix):
            title = title[: -len(suffix)].strip()
        published = entry.get("published_parsed")
        if published is None:
            return None
        return NewsArticle(
            title=title,
            # Google's RSS summary just repeats the headline as HTML, so it is not worth tokens.
            summary=None,
            url=entry["link"],
            source=source,
            published_at=datetime.fromtimestamp(calendar.timegm(published), tz=UTC),
        )
    except (KeyError, TypeError, ValueError):
        return None


@network_retry
def fetch_google_news(query: str, lookback_hours: int) -> list[NewsArticle]:
    days = max(1, -(-lookback_hours // 24))
    url = GOOGLE_NEWS_URL.format(query=quote_plus(query), days=days)
    # Fetch ourselves so there is a timeout; feedparser's own fetcher has none.
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        feed = feedparser.parse(response.read())
    if feed.get("bozo") and not feed.get("entries"):
        raise RuntimeError(f"Google News RSS failed: {feed.get('bozo_exception')}")
    return [article for entry in feed.entries if (article := parse_google_entry(entry))]


def filter_recent(
    articles: list[NewsArticle], now: datetime, lookback_hours: int
) -> list[NewsArticle]:
    cutoff = now - timedelta(hours=lookback_hours)
    return [a for a in articles if cutoff <= a.published_at <= now + timedelta(minutes=5)]


def price_as_of(price_date: date) -> datetime:
    """When the close used as price_at_signal was set: 16:00 New York time, in UTC.

    Outcomes are measured from this close, so news published after it is already part of the
    measured move: using it would be look-ahead.
    """
    return datetime.combine(price_date, US_MARKET_CLOSE, tzinfo=US_MARKET_TZ).astimezone(UTC)


def filter_before(
    articles: list[NewsArticle], cutoff: datetime, lookback_hours: int
) -> list[NewsArticle]:
    """News published in the `lookback_hours` up to and including `cutoff`."""
    start = cutoff - timedelta(hours=lookback_hours)
    return [a for a in articles if start < a.published_at <= cutoff]


def _name_pattern(name: str) -> re.Pattern[str]:
    # Whole-word match that also works for names with punctuation such as "J&J".
    return re.compile(rf"(?<![\w&]){re.escape(name)}(?![\w&])", re.IGNORECASE)


def _ticker_pattern(ticker: str) -> re.Pattern[str]:
    """Ticker mentions. Short tickers (V, KO, UL) collide with ordinary words, so they only
    count in market notation such as "$V", "(V)" or "NYSE: V"."""
    t = re.escape(ticker)
    if len(ticker) >= 3:
        return re.compile(rf"(?<![A-Za-z]){t}(?![A-Za-z])")
    return re.compile(rf"(\${t}\b|\({t}\)|(NYSE|NASDAQ|Nasdaq)\s*:\s*{t}\b)")


def is_relevant(article: NewsArticle, ticker: str, names: list[str]) -> bool:
    """Is the headline (or summary) about this company at all?"""
    text_value = f"{article.title} {article.summary or ''}"
    if _ticker_pattern(ticker).search(text_value):
        return True
    return any(_name_pattern(name).search(text_value) for name in names if name.strip())


def _normalize_url(url: str) -> str:
    return url.strip().split("#")[0].rstrip("/").lower()


def _normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", title.lower()).strip()


def _word_overlap(a: str, b: str) -> float:
    words_a, words_b = set(a.split()), set(b.split())
    if not words_a or not words_b:
        return 0.0
    return len(words_a & words_b) / min(len(words_a), len(words_b))


def _same_story(a: str, b: str) -> bool:
    return (
        SequenceMatcher(None, a, b).ratio() >= TITLE_SIMILARITY_THRESHOLD
        or _word_overlap(a, b) >= TITLE_WORD_OVERLAP_THRESHOLD
    )


def dedupe(articles: list[NewsArticle]) -> list[NewsArticle]:
    """Drop repeated URLs and near-identical headlines, keeping the newest copy."""
    kept: list[NewsArticle] = []
    seen_urls: set[str] = set()
    kept_titles: list[str] = []
    for article in sorted(articles, key=lambda a: a.published_at, reverse=True):
        url = _normalize_url(article.url)
        title = _normalize_title(article.title)
        if url in seen_urls:
            continue
        if any(_same_story(title, other) for other in kept_titles):
            continue
        seen_urls.add(url)
        kept_titles.append(title)
        kept.append(article)
    return kept


def select_news(
    articles: list[NewsArticle],
    *,
    ticker: str,
    lookback_hours: int,
    max_items: int,
    now: datetime,
    cutoff: datetime | None = None,
    names: list[str] | None = None,
) -> list[NewsArticle]:
    """Time window, relevance, near-duplicate removal and the cap, in that order.

    With `cutoff` (the price close the signal is measured from) only news published before it
    is kept; without it, the window ends now (the original behaviour).
    """
    if cutoff is not None:
        window = filter_before(articles, cutoff, lookback_hours)
    else:
        window = filter_recent(articles, now, lookback_hours)
    relevant = [a for a in window if is_relevant(a, ticker, names)] if names else window
    selected = dedupe(relevant)[:max_items]
    logger.debug(
        "news %s: fetched=%d in_window=%d relevant=%d selected=%d",
        ticker,
        len(articles),
        len(window),
        len(relevant),
        len(selected),
    )
    return selected


def collect_news(
    ticker: str,
    query: str,
    *,
    lookback_hours: int,
    max_items: int,
    now: datetime | None = None,
    cutoff: datetime | None = None,
    names: list[str] | None = None,
    extra: list[NewsArticle] | None = None,
) -> list[NewsArticle]:
    """Merge both sources (plus `extra`, e.g. items an orchestrator already fetched) and select.

    One source failing is logged and does not stop the other.
    """
    now = now or datetime.now(UTC)
    # Google's `when:` window counts back from now, so it must reach the start of the window.
    window_start = (cutoff or now) - timedelta(hours=lookback_hours)
    google_hours = max(lookback_hours, int((now - window_start).total_seconds() // 3600) + 1)
    articles: list[NewsArticle] = list(extra or [])
    for name, fetch in (
        ("yahoo", lambda: fetch_yahoo_news(ticker)),
        ("google", lambda: fetch_google_news(query, google_hours)),
    ):
        try:
            articles.extend(fetch())
        except Exception as exc:
            logger.warning("News source %s failed for %s: %s", name, ticker, exc)

    return select_news(
        articles,
        ticker=ticker,
        lookback_hours=lookback_hours,
        max_items=max_items,
        now=now,
        cutoff=cutoff,
        names=names,
    )
