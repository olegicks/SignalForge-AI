"""Analyzer interface. Each LLM provider is one subclass of `Analyzer`."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from pipeline.collectors.news import NewsArticle
from pipeline.collectors.prices import PriceMetrics
from pipeline.features import Features

SignalType = Literal["bullish", "bearish", "neutral"]
RiskLevel = Literal["low", "medium", "high"]
RelativeSignal = Literal["outperform", "underperform", "neutral"]
EventType = Literal[
    "earnings",
    "guidance",
    "analyst_rating",
    "m_and_a",
    "legal_regulatory",
    "product",
    "macro",
    "noise",
]

SCORE_MIN, SCORE_MAX = 1, 10
MAX_KEY_FACTORS = 4


class SignalFields(BaseModel):
    signal: SignalType
    score: int = Field(description="1 (very bearish) to 10 (very bullish); 5 is neutral")
    risk: RiskLevel
    confidence: float = Field(description="0 to 1")
    reasoning: str = Field(description="2-3 plain sentences")
    key_factors: list[str] = Field(description="Up to 4 short strings")


# The structure the model is asked to fill in. Kept free of numeric constraints so it works
# with strict structured outputs; ranges are enforced afterwards in validation. The model cites
# news by item number rather than copying URLs: news URLs are long and token-heavy, and a
# number can only ever point at an item we actually provided. (No docstring: it would be sent
# to the model as part of the schema.)
class LLMSignal(SignalFields):
    source_ids: list[int] = Field(description="Numbers of the news items you relied on")


# Prompt v2: assess every item first, then predict the return relative to SPY with a
# probability. Same rules as above: no docstrings, ranges enforced in validation.
class NewsAssessment(BaseModel):
    id: int = Field(description="The item number")
    event_type: EventType
    novelty: Literal["new", "priced_in", "unclear"]
    impact: Literal["positive", "negative", "neutral"]


class LLMSignalV2(BaseModel):
    news: list[NewsAssessment] = Field(description="One entry per numbered news item")
    relative_signal: RelativeSignal = Field(
        description="Expected direction of the return in excess of SPY over the next 7 days"
    )
    p_outperform_7d: float = Field(description="Probability (0-1) of beating SPY over 7 days")
    p_outperform_30d: float = Field(description="Probability (0-1) of beating SPY over 30 days")
    signal: SignalType = Field(description="Expected absolute direction over 7 days")
    risk: RiskLevel
    reasoning: str = Field(description="2-3 plain sentences")
    key_factors: list[str] = Field(description="Up to 4 short strings")
    source_ids: list[int] = Field(description="Numbers of the news items you relied on")


class SignalResult(SignalFields):
    sources: list[str]
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    # Prompt v2 additions (None for v1 results).
    prompt_version: str = "v1"
    relative_signal: RelativeSignal | None = None
    p_outperform_7d: float | None = None
    p_outperform_30d: float | None = None
    news_assessment: list[dict] | None = None


@dataclass
class AnalysisContext:
    """Extra input for prompt v2: who the company is and the features computed in code."""

    name: str | None = None
    features: Features | None = None
    price_close_label: str | None = None  # e.g. "2026-12-15 close"


class AnalyzerError(RuntimeError):
    pass


class Analyzer(ABC):
    @property
    @abstractmethod
    def model_name(self) -> str: ...

    @property
    def prompt_version(self) -> str:
        return "v1"

    @abstractmethod
    def analyze(
        self,
        ticker: str,
        metrics: PriceMetrics,
        news: list[NewsArticle],
        context: AnalysisContext | None = None,
    ) -> SignalResult: ...
