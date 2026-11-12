"""API response models."""

import re
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class HealthOut(BaseModel):
    status: str
    database: bool


class RunOut(ORMModel):
    id: int
    started_at: datetime
    finished_at: datetime | None
    status: str
    tickers_processed: int
    tickers_failed: int
    input_tokens: int
    output_tokens: int
    est_cost_usd: float
    model: str | None
    error_summary: str | None


class SignalOut(ORMModel):
    id: int
    run_id: int
    ticker: str
    as_of_date: date
    signal: str
    score: int
    risk: str
    confidence: float
    reasoning: str
    key_factors: list[str]
    sources: list[str]
    price_at_signal: float
    model: str
    created_at: datetime
    price_7d: float | None
    return_7d: float | None
    price_30d: float | None
    return_30d: float | None
    price_date: date | None
    benchmark_return_7d: float | None
    benchmark_return_30d: float | None
    evaluated_7d_at: datetime | None
    evaluated_30d_at: datetime | None


class LatestSignalOut(SignalOut):
    """A latest signal plus the same ticker's previous one, to show day-over-day change."""

    previous_signal: str | None = None
    previous_score: int | None = None
    previous_as_of_date: date | None = None


class LatestSignalsOut(BaseModel):
    as_of_date: date | None
    signals: list[LatestSignalOut]


class NewsOut(ORMModel):
    id: int
    ticker: str
    title: str
    summary: str | None
    url: str
    source: str
    published_at: datetime


class PricePoint(ORMModel):
    date: date
    close: float


class TickerDetailOut(BaseModel):
    ticker: str
    name: str | None
    signals: list[SignalOut]
    news: list[NewsOut]
    prices: list[PricePoint]


class ConfidenceBucketStats(BaseModel):
    bucket: str
    count: int
    hits: int
    hit_rate: float | None


class SignalTypeStats(BaseModel):
    count: int
    hits: int | None
    hit_rate: float | None
    # Hit rate random calls of this type would get in the same market (share of stocks that
    # rose for bullish, fell for bearish).
    expected_hit_rate: float | None
    avg_return: float | None
    avg_excess_return: float | None


class HorizonStats(BaseModel):
    horizon_days: int
    evaluated: int
    directional: int
    hits: int
    hit_rate: float | None
    hit_rate_ci: list[float] | None = Field(description="95% Wilson interval [low, high]")
    expected_hit_rate: float | None
    base_rate_up: float | None
    relative_directional: int
    relative_hits: int
    relative_hit_rate: float | None
    relative_hit_rate_ci: list[float] | None
    avg_benchmark_return: float | None
    by_signal: dict[str, SignalTypeStats]
    by_confidence: list[ConfidenceBucketStats]


class EvaluatedSignalOut(SignalOut):
    # True when a newer signal measures the same price window; it is left out of the stats.
    overlaps_newer: bool = False


class TrackRecordOut(BaseModel):
    total_signals: int
    # Signals left out because a newer one covers the same price window (e.g. weekend runs).
    overlapping_excluded: int
    horizons: list[HorizonStats]
    recent_evaluated: list[EvaluatedSignalOut]


# --- Ask the news ------------------------------------------------------------


class AskIn(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=300)]
    ticker: str | None = Field(default=None, max_length=10)

    @field_validator("ticker")
    @classmethod
    def normalise_ticker(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z.\-]{0,9}", value):
            raise ValueError("ticker must be letters, '.' or '-'")
        return value


class AskSourceOut(BaseModel):
    id: int = Field(description="The item number the answer cites as [id]")
    kind: Literal["news", "signal"]
    title: str
    url: str = Field(description="Article URL, or a relative dashboard link for signals")
    source: str
    published_at: datetime
    ticker: str
    similarity: float


class AskTokensOut(BaseModel):
    embedding: int
    input: int
    output: int


class AskOut(BaseModel):
    answer: str
    sources: list[AskSourceOut]
    sufficient_evidence: bool
    retrieved_count: int
    tokens: AskTokensOut
    est_cost_usd: float
