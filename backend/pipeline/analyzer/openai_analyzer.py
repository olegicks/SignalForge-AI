"""Analyzer backed by OpenAI Structured Outputs (Responses API, parsed into Pydantic)."""

import logging
from typing import Any

from openai import OpenAI
from pydantic import BaseModel, ValidationError

from core.config import Settings
from pipeline.analyzer.base import (
    AnalysisContext,
    Analyzer,
    AnalyzerError,
    LLMSignal,
    LLMSignalV2,
    SignalResult,
)
from pipeline.analyzer.prompts import (
    PROMPT_V2,
    SYSTEM_PROMPT,
    SYSTEM_PROMPT_V2,
    build_user_prompt,
    build_user_prompt_v2,
)
from pipeline.analyzer.validation import resolve_source_ids, result_from_v2, validate_result
from pipeline.collectors.news import NewsArticle
from pipeline.collectors.prices import PriceMetrics

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 60
PROMPT_VERSIONS = ("v1", PROMPT_V2)


class OpenAIAnalyzer(Analyzer):
    def __init__(self, settings: Settings, client: OpenAI | None = None) -> None:
        if not settings.openai_model:
            raise AnalyzerError("OPENAI_MODEL is not set")
        if settings.analyzer_prompt_version not in PROMPT_VERSIONS:
            raise AnalyzerError(
                f"Unknown ANALYZER_PROMPT_VERSION: {settings.analyzer_prompt_version!r}"
            )
        self._model = settings.openai_model
        self._prompt_version = settings.analyzer_prompt_version
        # v2 asks for one assessment per news item, so it needs a larger output cap.
        self._max_output_tokens = (
            settings.llm_max_output_tokens_v2
            if self._prompt_version == PROMPT_V2
            else settings.llm_max_output_tokens
        )
        self._reasoning_effort = settings.openai_reasoning_effort
        if client is None:
            api_key = settings.openai_api_key.get_secret_value()
            if not api_key:
                raise AnalyzerError("OPENAI_API_KEY is not set")
            client = OpenAI(api_key=api_key, timeout=REQUEST_TIMEOUT_SECONDS, max_retries=2)
        self._client = client

    @property
    def model_name(self) -> str:
        return self._model

    @property
    def prompt_version(self) -> str:
        return self._prompt_version

    def _parse(
        self, ticker: str, instructions: str, prompt: str, schema: type[BaseModel]
    ) -> tuple[Any, int, int]:
        extra: dict[str, Any] = {}
        if self._reasoning_effort:
            extra["reasoning"] = {"effort": self._reasoning_effort}
        try:
            response = self._client.responses.parse(
                model=self._model,
                instructions=instructions,
                input=prompt,
                text_format=schema,
                max_output_tokens=self._max_output_tokens,
                store=False,
                **extra,
            )
        except ValidationError as exc:
            # The SDK parses before returning; a reply cut off at the token cap lands here.
            raise AnalyzerError(
                f"Unparseable output for {ticker} (likely cut off at the output cap of "
                f"{self._max_output_tokens} tokens): {exc.errors()[0]['msg']}"
            ) from exc

        usage = response.usage
        input_tokens = usage.input_tokens if usage else 0
        output_tokens = usage.output_tokens if usage else 0
        parsed = response.output_parsed
        if parsed is None:
            reason = getattr(response.incomplete_details, "reason", None) or response.status
            raise AnalyzerError(
                f"No structured output for {ticker} (status={response.status}, reason={reason}, "
                f"output_tokens={output_tokens})"
            )
        return parsed, input_tokens, output_tokens

    def analyze(
        self,
        ticker: str,
        metrics: PriceMetrics,
        news: list[NewsArticle],
        context: AnalysisContext | None = None,
    ) -> SignalResult:
        if self._prompt_version == PROMPT_V2:
            context = context or AnalysisContext()
            prompt = build_user_prompt_v2(
                ticker,
                metrics,
                news,
                name=context.name,
                features=context.features,
                close_label=context.price_close_label or f"{metrics.last_date.isoformat()} close",
            )
            parsed, input_tokens, output_tokens = self._parse(
                ticker, SYSTEM_PROMPT_V2, prompt, LLMSignalV2
            )
            return result_from_v2(
                parsed,
                news,
                model=self._model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )

        parsed, input_tokens, output_tokens = self._parse(
            ticker, SYSTEM_PROMPT, build_user_prompt(ticker, metrics, news), LLMSignal
        )
        result = SignalResult(
            **parsed.model_dump(exclude={"source_ids"}),
            sources=resolve_source_ids(parsed.source_ids, news),
            model=self._model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
        return validate_result(result, news)
