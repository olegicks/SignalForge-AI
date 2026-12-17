"""Offline walk-forward replay: old vs new strategy vs baselines, on the same windows.

    python -m evaluation.replay --dry-run            # windows, news coverage, cost estimate
    python -m evaluation.replay                      # run (calls the model for prompt v2)
    python -m evaluation.replay --backfill-features  # also store features on old signals

Rules that keep it honest:
- One window per (ticker, price close): the newest signal per window, as in the track record.
- Inputs strictly from before each signal: prices up to its price close; news published before
  that close AND already stored when the original signal was created (fetched_at <= created_at).
- Outcomes from downloaded closes: from the price close to the first close on or after
  as_of + horizon, minus SPY over the same dates; windows whose target close isn't in yet are
  left out.
- Every setting (prompt, thresholds, calibration minimum, split date) is fixed up front. The
  final test window (as_of >= --split) is never used to choose anything; calibration and the
  ensemble are fitted walk-forward on outcomes matured before each window.
"""

import argparse
import json
import logging
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
import yfinance as yf
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.stats import ABSOLUTE_TO_RELATIVE, independent_windows
from core.config import Settings, get_settings
from core.db import make_engine
from core.models import NewsItem, Signal
from evaluation.metrics import Prediction, paired_difference, summarise
from pipeline.analyzer.base import AnalysisContext
from pipeline.analyzer.openai_analyzer import OpenAIAnalyzer
from pipeline.calibration import Observation, logit, sigmoid, v1_probability, walk_forward
from pipeline.collectors.market import BENCHMARK
from pipeline.collectors.news import NewsArticle, price_as_of, select_news
from pipeline.collectors.prices import compute_metrics
from pipeline.features import Features, compute_features
from pipeline.watchlist import WatchlistEntry, load_watchlist

logger = logging.getLogger("evaluation")

HORIZONS = (7, 30)
# Fixed before any results were looked at: about the first 60% of the 7-day windows are the
# development part, the rest the final test.
DEFAULT_SPLIT = date(2026, 11, 23)
PRICE_START = date(2026, 6, 1)
MIN_FIT = 50
DEFAULT_CACHE = Path(__file__).resolve().parent / ".cache" / "replay_v2.json"


@dataclass
class Window:
    signal_id: int
    ticker: str
    as_of: date
    price_date: date
    created_at: datetime
    v1_signal: str
    v1_confidence: float


# --- data --------------------------------------------------------------------------------------


def load_windows(session: Session) -> list[Window]:
    signals = list(session.scalars(select(Signal).where(Signal.price_date.is_not(None))))
    return sorted(
        (
            Window(
                signal_id=s.id,
                ticker=s.ticker,
                as_of=s.as_of_date,
                price_date=s.price_date,
                created_at=s.created_at,
                v1_signal=s.signal,
                v1_confidence=s.confidence,
            )
            for s in independent_windows(signals)
            if s.prompt_version == "v1"
        ),
        key=lambda w: (w.as_of, w.ticker),
    )


def load_news(session: Session) -> dict[str, list[tuple[NewsArticle, datetime]]]:
    news: dict[str, list[tuple[NewsArticle, datetime]]] = {}
    for item in session.scalars(select(NewsItem)):
        article = NewsArticle(
            title=item.title,
            summary=item.summary,
            url=item.url,
            source=item.source,
            published_at=item.published_at,
        )
        news.setdefault(item.ticker, []).append((article, item.fetched_at))
    return news


def news_for(
    window: Window,
    rows: list[tuple[NewsArticle, datetime]],
    entry: WatchlistEntry,
    settings: Settings,
) -> list[NewsArticle]:
    """What the pipeline could have known: published before the close, stored before the signal."""
    known = [a for a, fetched in rows if fetched <= window.created_at]
    return select_news(
        known,
        ticker=entry.ticker,
        lookback_hours=settings.news_lookback_hours,
        max_items=settings.max_news_per_ticker,
        now=window.created_at,
        cutoff=price_as_of(window.price_date),
        names=entry.names,
    )


def download_market(symbols: Sequence[str], start: date, end: date) -> dict[str, pd.DataFrame]:
    frame = yf.download(
        list(symbols),
        start=start.isoformat(),
        end=(end + timedelta(days=1)).isoformat(),
        interval="1d",
        auto_adjust=True,
        progress=False,
        threads=True,
        multi_level_index=True,
    )
    market = {}
    for symbol in symbols:
        if symbol not in frame["Close"].columns:
            continue
        data = pd.DataFrame({"Close": frame["Close"][symbol], "Volume": frame["Volume"][symbol]})
        market[symbol] = data.dropna(subset=["Close"])
    return market


def history_until(frame: pd.DataFrame, day: date) -> pd.DataFrame:
    return frame[[ts.date() <= day for ts in frame.index]]


def first_close_on_or_after(frame: pd.DataFrame, day: date, before: date) -> float | None:
    later = frame[[day <= ts.date() < before for ts in frame.index]]
    return float(later["Close"].iloc[0]) if not later.empty else None


def close_on_or_before(frame: pd.DataFrame, day: date) -> float | None:
    earlier = history_until(frame, day)
    return float(earlier["Close"].iloc[-1]) if not earlier.empty else None


def realised_excess(
    market: dict[str, pd.DataFrame], window: Window, horizon: int, today: date
) -> float | None:
    stock, spy = market.get(window.ticker), market.get(BENCHMARK)
    if stock is None or spy is None:
        return None
    target = window.as_of + timedelta(days=horizon)
    values = [
        close_on_or_before(stock, window.price_date),
        first_close_on_or_after(stock, target, today),
        close_on_or_before(spy, window.price_date),
        first_close_on_or_after(spy, target, today),
    ]
    if any(v is None for v in values):
        return None
    s0, s1, b0, b1 = values
    return (s1 / s0 - 1) - (b1 / b0 - 1)


def features_at(
    market: dict[str, pd.DataFrame], entry: WatchlistEntry, day: date
) -> Features | None:
    stock = market.get(entry.ticker)
    if stock is None:
        return None
    history = history_until(stock, day)
    if history.empty:
        return None
    spy = market.get(BENCHMARK)
    sector = market.get(entry.sector_etf or "")
    return compute_features(
        history,
        spy_closes=history_until(spy, day)["Close"] if spy is not None else None,
        sector_closes=history_until(sector, day)["Close"] if sector is not None else None,
        sector_etf=entry.sector_etf,
    )


# --- prompt v2, replayed -----------------------------------------------------------------------


class V2Cache:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()
        self.data: dict[str, dict] = json.loads(path.read_text()) if path.exists() else {}

    def key(self, window: Window) -> str:
        return f"{window.ticker}|{window.as_of.isoformat()}"

    def put(self, window: Window, value: dict) -> None:
        with self.lock:
            self.data[self.key(window)] = value
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=1))


def replay_v2(
    window: Window,
    news: list[NewsArticle],
    entry: WatchlistEntry,
    features: Features | None,
    market: dict[str, pd.DataFrame],
    analyzer: OpenAIAnalyzer,
) -> dict:
    if not news:
        return {"relative_signal": "neutral", "p7": 0.5, "p30": 0.5, "in": 0, "out": 0, "news": 0}
    history = history_until(market[window.ticker], window.price_date)
    metrics = compute_metrics(window.ticker, history)
    result = analyzer.analyze(
        window.ticker,
        metrics,
        news,
        AnalysisContext(
            name=entry.name,
            features=features,
            price_close_label=f"{window.price_date.isoformat()} close",
        ),
    )
    return {
        "relative_signal": result.relative_signal,
        "p7": result.p_outperform_7d,
        "p30": result.p_outperform_30d,
        "in": result.input_tokens,
        "out": result.output_tokens,
        "news": len(news),
        "noise": sum(1 for a in result.news_assessment or [] if a["event_type"] == "noise"),
    }


# --- walk-forward models -----------------------------------------------------------------------


def logistic_fit(rows: list[tuple[list[float], bool]], ridge: float = 1.0) -> list[float]:
    """Logistic regression (intercept + features) by Newton's method with an L2 penalty."""
    k = len(rows[0][0]) + 1
    w = [0.0] * k
    for _ in range(50):
        grad = [ridge * wi for wi in w]
        grad[0] -= ridge * w[0]  # don't shrink the intercept
        hess = [[(ridge if i == j and i > 0 else 0.0) for j in range(k)] for i in range(k)]
        for x, y in rows:
            xs = [1.0, *x]
            q = sigmoid(sum(wi * xi for wi, xi in zip(w, xs, strict=True)))
            for i in range(k):
                grad[i] += (q - y) * xs[i]
                for j in range(k):
                    hess[i][j] += q * (1 - q) * xs[i] * xs[j]
        step = _solve(hess, grad)
        w = [wi - si for wi, si in zip(w, step, strict=True)]
        if max(abs(s) for s in step) < 1e-8:
            break
    return w


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination for the small Newton systems."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        m[col], m[pivot] = m[pivot], m[col]
        if abs(m[col][col]) < 1e-12:
            return [0.0] * n
        for r in range(n):
            if r != col:
                factor = m[r][col] / m[col][col]
                m[r] = [x - factor * y for x, y in zip(m[r], m[col], strict=True)]
    return [m[i][n] / m[i][i] for i in range(n)]


def ensemble_x(p_v2: float, momentum: float | None) -> list[float]:
    return [logit(p_v2), 10 * (momentum or 0.0)]


# --- evaluation --------------------------------------------------------------------------------


def side(p: float) -> str:
    return "outperform" if p > 0.5 else "underperform" if p < 0.5 else "neutral"


def evaluate(
    windows: list[Window],
    v2: dict[str, dict],
    features: dict[int, Features | None],
    excess: dict[tuple[int, int], float],
    split: date,
    include_v2: bool = True,
) -> dict:
    """Score every strategy on the same windows. Without v2 answers (include_v2=False) only
    the strategies that need no model are compared: v1 as stored, momentum, always-outperform."""
    report: dict = {"split": split.isoformat(), "horizons": {}}
    for h in HORIZONS:
        rows = [
            w
            for w in windows
            if (w.signal_id, h) in excess and (not include_v2 or f"{w.ticker}|{w.as_of}" in v2)
        ]
        if not rows:
            continue
        preds: dict[str, list[Prediction]] = {
            name: []
            for name in (
                "llm_v1",
                "llm_v2",
                "llm_v2_calibrated",
                "momentum",
                "always_outperform",
                "ensemble",
            )
        }
        p_v2 = [v2[f"{w.ticker}|{w.as_of}"][f"p{h}"] if include_v2 else 0.5 for w in rows]
        observations = [
            Observation(as_of=w.as_of, p=p, outcome=excess[(w.signal_id, h)] > 0)
            for w, p in zip(rows, p_v2, strict=True)
        ]
        calibrated = walk_forward(observations, h, MIN_FIT)
        momentum = [
            f.rel_spy_30d if (f := features.get(w.signal_id)) is not None else None for w in rows
        ]
        for i, w in enumerate(rows):
            e = excess[(w.signal_id, h)]
            v2_row = v2.get(f"{w.ticker}|{w.as_of}", {"relative_signal": "neutral"})
            mom = momentum[i]
            preds["llm_v1"].append(
                Prediction(
                    w.as_of,
                    ABSOLUTE_TO_RELATIVE[w.v1_signal],
                    v1_probability(w.v1_signal, w.v1_confidence),
                    e,
                )
            )
            preds["llm_v2"].append(Prediction(w.as_of, v2_row["relative_signal"], p_v2[i], e))
            p_cal = calibrated[i] if calibrated[i] is not None else p_v2[i]
            cal_call = "neutral" if v2_row["relative_signal"] == "neutral" else side(p_cal)
            preds["llm_v2_calibrated"].append(Prediction(w.as_of, cal_call, p_cal, e))
            preds["momentum"].append(
                Prediction(w.as_of, side(0.5 + (mom or 0)) if mom else "neutral", None, e)
            )
            preds["always_outperform"].append(Prediction(w.as_of, "outperform", None, e))

            # Ensemble: logistic blend of the LLM probability and momentum, fitted only on
            # windows whose outcome had matured before this one.
            history = [
                (ensemble_x(p_v2[j], momentum[j]), excess[(rows[j].signal_id, h)] > 0)
                for j in range(len(rows))
                if rows[j].as_of + timedelta(days=h) < w.as_of
            ]
            if len(history) >= MIN_FIT and len({y for _, y in history}) == 2:
                weights = logistic_fit(history)
                x = [1.0, *ensemble_x(p_v2[i], mom)]
                p_ens = sigmoid(sum(a * b for a, b in zip(weights, x, strict=True)))
                preds["ensemble"].append(Prediction(w.as_of, side(p_ens), round(p_ens, 4), e))
            else:
                preds["ensemble"].append(Prediction(w.as_of, v2_row["relative_signal"], p_v2[i], e))

        block: dict = {}
        for part, keep in (
            ("development", lambda d: d < split),
            ("test", lambda d: d >= split),
            ("all", lambda d: True),
        ):
            part_preds = {name: [p for p in ps if keep(p.day)] for name, ps in preds.items()}
            if not include_v2:
                part_preds = {
                    k: v
                    for k, v in part_preds.items()
                    if k in ("llm_v1", "momentum", "always_outperform")
                }
            if not part_preds["llm_v1"]:
                continue
            pairs = (
                [
                    ("llm_v2", "llm_v1"),
                    ("llm_v2", "momentum"),
                    ("llm_v2_calibrated", "llm_v2"),
                    ("ensemble", "llm_v2"),
                    ("ensemble", "momentum"),
                    ("llm_v1", "momentum"),
                ]
                if include_v2
                else [("llm_v1", "momentum"), ("llm_v1", "always_outperform")]
            )
            block[part] = {
                "strategies": {name: summarise(ps) for name, ps in part_preds.items()},
                "comparisons": {
                    f"{a} vs {b}": paired_difference(part_preds[a], part_preds[b]) for a, b in pairs
                },
            }
        report["horizons"][str(h)] = block
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation.replay")
    parser.add_argument("--dry-run", action="store_true", help="Count windows; call no model")
    parser.add_argument("--split", type=date.fromisoformat, default=DEFAULT_SPLIT)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--out", type=Path, default=Path("../docs/evaluation-results.json"))
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--backfill-features", action="store_true")
    parser.add_argument(
        "--no-v2", action="store_true", help="Only strategies that need no model (v1, baselines)"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(message)s")
    for noisy in ("yfinance", "httpx", "httpx2", "openai", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    settings = get_settings().model_copy(update={"analyzer_prompt_version": "v2"})
    today = datetime.now(UTC).date()
    entries = {e.ticker: e for e in load_watchlist(settings.watchlist_path, 1000)}
    engine = make_engine(settings.database_url)
    with Session(engine) as session:
        windows = [w for w in load_windows(session) if w.ticker in entries]
        news = load_news(session)

    symbols = sorted(
        {*entries, BENCHMARK, *(e.sector_etf for e in entries.values() if e.sector_etf)}
    )
    market = download_market(symbols, PRICE_START, today)
    features = {w.signal_id: features_at(market, entries[w.ticker], w.price_date) for w in windows}
    excess = {
        (w.signal_id, h): x
        for w in windows
        for h in HORIZONS
        if (x := realised_excess(market, w, h, today)) is not None
    }
    evaluable = [w for w in windows if (w.signal_id, 7) in excess]
    selected = {
        w.signal_id: news_for(w, news.get(w.ticker, []), entries[w.ticker], settings)
        for w in evaluable
    }
    with_news = sum(1 for w in evaluable if selected[w.signal_id])
    logger.info(
        "windows=%d evaluable_7d=%d evaluable_30d=%d with_news=%d (%.0f%%)",
        len(windows),
        len(evaluable),
        sum(1 for w in windows if (w.signal_id, 30) in excess),
        with_news,
        100 * with_news / max(len(evaluable), 1),
    )

    cache = V2Cache(args.cache)
    todo = [w for w in evaluable if cache.key(w) not in cache.data]
    est = settings.estimate_cost_usd(1300 * with_news, 450 * with_news)
    logger.info("prompt v2 calls still to make: %d (full replay estimate ~$%.3f)", len(todo), est)
    if args.dry_run:
        return 0

    analyzer = None if args.no_v2 else OpenAIAnalyzer(settings)

    def work(w: Window) -> None:
        try:
            cache.put(
                w,
                replay_v2(
                    w,
                    selected[w.signal_id],
                    entries[w.ticker],
                    features[w.signal_id],
                    market,
                    analyzer,
                ),
            )
        except Exception as exc:
            logger.warning("v2 replay failed %s %s: %s", w.ticker, w.as_of, exc)

    if analyzer is not None:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            list(pool.map(work, todo))

    used_in = sum(v.get("in", 0) for v in cache.data.values())
    used_out = sum(v.get("out", 0) for v in cache.data.values())
    report = evaluate(
        evaluable, cache.data, features, excess, args.split, include_v2=not args.no_v2
    )
    report["meta"] = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "model": settings.openai_model,
        "windows": len(evaluable),
        "windows_with_news": with_news,
        "v2_calls": sum(1 for v in cache.data.values() if v.get("in")),
        "v2_tokens": {"input": used_in, "output": used_out},
        "v2_cost_usd": round(settings.estimate_cost_usd(used_in, used_out), 4),
        "noise_share": round(
            sum(v.get("noise", 0) for v in cache.data.values())
            / max(sum(v.get("news", 0) for v in cache.data.values()), 1),
            4,
        ),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=1) + "\n")
    logger.info("wrote %s", args.out)

    if args.backfill_features:
        with Session(engine) as session:
            count = 0
            for s in session.scalars(select(Signal).where(Signal.features.is_(None))):
                entry = entries.get(s.ticker)
                f = features_at(market, entry, s.price_date) if entry and s.price_date else None
                if f is not None:
                    session.execute(
                        update(Signal)
                        .where(Signal.id == s.id)
                        .values(features={**f.as_dict(), "backfilled": True})
                    )
                    count += 1
            session.commit()
            logger.info("backfilled features on %d signals", count)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
