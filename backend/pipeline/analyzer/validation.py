"""Post-checks on model output. The model is never trusted to stay within the rules."""

from pipeline.analyzer.base import (
    MAX_KEY_FACTORS,
    SCORE_MAX,
    SCORE_MIN,
    LLMSignalV2,
    SignalResult,
)
from pipeline.collectors.news import NewsArticle


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def resolve_source_ids(source_ids: list[int], news: list[NewsArticle]) -> list[str]:
    """Map 1-based news item numbers to URLs, ignoring numbers that are out of range."""
    return [news[i - 1].url for i in source_ids if 1 <= i <= len(news)]


def validate_result(result: SignalResult, news: list[NewsArticle]) -> SignalResult:
    """Drop sources we did not provide, clamp numbers and trim lists."""
    allowed_urls = {article.url for article in news}
    sources: list[str] = []
    for url in result.sources:
        url = url.strip()
        if url in allowed_urls and url not in sources:
            sources.append(url)

    key_factors = [factor.strip() for factor in result.key_factors if factor.strip()]

    return result.model_copy(
        update={
            "score": int(clamp(round(result.score), SCORE_MIN, SCORE_MAX)),
            "confidence": round(clamp(result.confidence, 0.0, 1.0), 3),
            "reasoning": result.reasoning.strip(),
            "key_factors": key_factors[:MAX_KEY_FACTORS],
            "sources": sources,
        }
    )


def result_from_v2(
    parsed: LLMSignalV2,
    news: list[NewsArticle],
    *,
    model: str,
    input_tokens: int,
    output_tokens: int,
) -> SignalResult:
    """Turn a prompt-v2 answer into a validated SignalResult.

    Probabilities are clamped to [0, 1]; a relative call that contradicts its own probability
    becomes neutral; assessments of items we did not provide are dropped; noise items never
    count as sources. Score and confidence are derived from the 7-day probability so the
    legacy fields stay meaningful.
    """
    p7 = round(clamp(parsed.p_outperform_7d, 0.0, 1.0), 4)
    p30 = round(clamp(parsed.p_outperform_30d, 0.0, 1.0), 4)
    relative = parsed.relative_signal
    if (relative == "outperform" and p7 <= 0.5) or (relative == "underperform" and p7 >= 0.5):
        relative = "neutral"

    assessments = {a.id: a for a in parsed.news if 1 <= a.id <= len(news)}
    noise = {i for i, a in assessments.items() if a.event_type == "noise"}
    cited = [i for i in dict.fromkeys(parsed.source_ids) if 1 <= i <= len(news) and i not in noise]

    result = SignalResult(
        signal=parsed.signal,
        score=int(clamp(round(1 + 9 * p7), SCORE_MIN, SCORE_MAX)),
        risk=parsed.risk,
        confidence=round(abs(p7 - 0.5) * 2, 3),
        reasoning=parsed.reasoning,
        key_factors=parsed.key_factors,
        sources=resolve_source_ids(cited, news),
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        prompt_version="v2",
        relative_signal=relative,
        p_outperform_7d=p7,
        p_outperform_30d=p30,
        news_assessment=[a.model_dump() for _, a in sorted(assessments.items())],
    )
    return validate_result(result, news)
