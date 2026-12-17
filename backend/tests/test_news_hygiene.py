from datetime import UTC, date, datetime, timedelta

from pipeline.collectors.news import (
    NewsArticle,
    dedupe,
    filter_before,
    is_relevant,
    price_as_of,
    select_news,
)

CLOSE = datetime(2026, 12, 15, 21, 0, tzinfo=UTC)  # 16:00 New York in winter


def article(title: str, hours_before_close: float, url: str | None = None) -> NewsArticle:
    return NewsArticle(
        title=title,
        summary=None,
        url=url or f"https://news.example.com/{abs(hash((title, hours_before_close)))}",
        source="Reuters",
        published_at=CLOSE - timedelta(hours=hours_before_close),
    )


def test_price_as_of_is_the_new_york_close_in_utc() -> None:
    assert price_as_of(date(2026, 12, 15)) == CLOSE  # EST, UTC-5
    assert price_as_of(date(2026, 7, 15)) == datetime(2026, 7, 15, 20, 0, tzinfo=UTC)  # EDT


def test_news_after_the_close_is_dropped() -> None:
    items = [
        article("Before close", 2),
        article("At the close", 0),
        article("After close (look-ahead)", -3),
        article("Too old", 49),
    ]
    kept = filter_before(items, CLOSE, lookback_hours=48)
    assert [a.title for a in kept] == ["Before close", "At the close"]


def test_relevance_by_ticker_name_and_alias() -> None:
    names = ["Alphabet", "Google", "YouTube"]
    assert is_relevant(article("Google wins antitrust appeal", 1), "GOOGL", names)
    assert is_relevant(article("GOOGL slips after earnings", 1), "GOOGL", names)
    assert not is_relevant(article("5 AI stocks to buy now", 1), "GOOGL", names)
    # Whole words only: "Metaverse" is not Meta.
    assert not is_relevant(article("Metaverse hype fades", 1), "META", ["Meta Platforms", "Meta"])


def test_short_tickers_need_market_notation() -> None:
    names = ["Visa"]
    assert not is_relevant(article("Plan V for the economy", 1), "V", names)
    assert is_relevant(article("Payments stocks rally (V)", 1), "V", names)
    assert is_relevant(article("Visa beats estimates", 1), "V", names)
    assert is_relevant(article("J&J talc ruling", 1), "JNJ", ["Johnson & Johnson", "J&J"])


def test_dedupe_catches_reworded_copies_of_one_story() -> None:
    items = [
        article("Nvidia shares fall as China curbs AI chip sales", 1),
        article("China curbs AI chip sales, Nvidia shares fall", 2),
        article("Nvidia unveils new data-center GPU", 3),
    ]
    assert [a.title for a in dedupe(items)] == [
        "Nvidia shares fall as China curbs AI chip sales",
        "Nvidia unveils new data-center GPU",
    ]


def test_select_news_applies_window_relevance_dedupe_and_cap() -> None:
    items = [
        article("Apple supplier news", 1),
        article("Apple supplier news!", 1.5),  # duplicate
        article("Markets wrap: stocks mixed", 2),  # not about Apple
        article("Apple after the bell", -1),  # after the close
        article("Apple older story", 10),
        article("Apple oldest story", 20),
    ]
    selected = select_news(
        items,
        ticker="AAPL",
        lookback_hours=48,
        max_items=2,
        now=CLOSE + timedelta(hours=16),
        cutoff=CLOSE,
        names=["Apple"],
    )
    assert [a.title for a in selected] == ["Apple supplier news", "Apple older story"]
