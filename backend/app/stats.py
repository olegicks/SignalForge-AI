"""Track-record maths, kept free of the database so it is easy to test.

A bullish signal hits when its return is above 0, a bearish one when it is below 0.
Neutral signals have no direction, so they are left out of hit rates (but their average
return is still reported).

Small samples are noisy, so hit rates come with a 95% Wilson confidence interval and with the
hit rate that random calls with the same bullish/bearish mix would get in the same market.
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from app.schemas import (
    ConfidenceBucketStats,
    HorizonStats,
    RelativeHorizonStats,
    ReliabilityBinOut,
    SignalTypeStats,
)
from pipeline.calibration import brier_score, reliability_table, v1_probability

SIGNAL_TYPES = ("bullish", "bearish", "neutral")
# (label, lower bound inclusive, upper bound exclusive); the last bucket includes 1.0.
CONFIDENCE_BUCKETS = (("0.0-0.4", 0.0, 0.4), ("0.4-0.7", 0.4, 0.7), ("0.7-1.0", 0.7, 1.01))


@dataclass(frozen=True)
class Outcome:
    signal: str
    confidence: float
    ret: float
    benchmark: float | None = None

    @property
    def excess(self) -> float | None:
        """Return over the benchmark (SPY) for the same window."""
        return None if self.benchmark is None else self.ret - self.benchmark


class Windowed(Protocol):
    ticker: str
    as_of_date: date
    price_date: date | None


def independent_windows[W: Windowed](signals: Iterable[W]) -> list[W]:
    """Keep one signal per (ticker, price window): the newest.

    A weekend signal and the next Monday's both start from Friday's close and end at the same
    target close, so they measure one price move. Counting both would double-count it.
    """
    newest: dict[tuple[str, date], W] = {}
    for s in signals:
        key = (s.ticker, s.price_date or s.as_of_date)
        if key not in newest or s.as_of_date > newest[key].as_of_date:
            newest[key] = s
    return list(newest.values())


def wilson_interval(hits: int, total: int, z: float = 1.96) -> list[float] | None:
    """95% confidence interval for a hit rate; honest about small samples."""
    if total == 0:
        return None
    p = hits / total
    denom = 1 + z**2 / total
    centre = (p + z**2 / (2 * total)) / denom
    half = z * math.sqrt(p * (1 - p) / total + z**2 / (4 * total**2)) / denom
    return [round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)]


def is_hit(signal: str, ret: float) -> bool | None:
    if signal == "bullish":
        return ret > 0
    if signal == "bearish":
        return ret < 0
    return None


def _rate(hits: int, total: int) -> float | None:
    return round(hits / total, 4) if total else None


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 6) if values else None


def horizon_stats(horizon_days: int, outcomes: list[Outcome]) -> HorizonStats:
    directional = [o for o in outcomes if o.signal != "neutral"]
    hits = sum(1 for o in directional if is_hit(o.signal, o.ret))

    # Relative hits: did a bullish call beat the market, or a bearish call lag it?
    with_benchmark = [o for o in directional if o.excess is not None]
    relative_hits = sum(1 for o in with_benchmark if is_hit(o.signal, o.excess or 0.0))

    # What random calls would hit in this market: a bullish call hits as often as stocks rose,
    # a bearish one as often as they fell.
    share_up = _rate(sum(1 for o in outcomes if o.ret > 0), len(outcomes))
    share_down = _rate(sum(1 for o in outcomes if o.ret < 0), len(outcomes))
    expected = {"bullish": share_up, "bearish": share_down, "neutral": None}

    by_signal: dict[str, SignalTypeStats] = {}
    for signal_type in SIGNAL_TYPES:
        of_type = [o for o in outcomes if o.signal == signal_type]
        type_hits = sum(1 for o in of_type if is_hit(o.signal, o.ret))
        directional_type = signal_type != "neutral"
        by_signal[signal_type] = SignalTypeStats(
            count=len(of_type),
            hits=type_hits if directional_type else None,
            hit_rate=_rate(type_hits, len(of_type)) if directional_type else None,
            expected_hit_rate=expected[signal_type] if of_type else None,
            avg_return=_mean([o.ret for o in of_type]),
            avg_excess_return=_mean([o.excess for o in of_type if o.excess is not None]),
        )

    expected_hits = sum(
        expected[o.signal] or 0.0 for o in directional if expected[o.signal] is not None
    )

    by_confidence: list[ConfidenceBucketStats] = []
    for label, low, high in CONFIDENCE_BUCKETS:
        bucket = [o for o in directional if low <= o.confidence < high]
        bucket_hits = sum(1 for o in bucket if is_hit(o.signal, o.ret))
        by_confidence.append(
            ConfidenceBucketStats(
                bucket=label,
                count=len(bucket),
                hits=bucket_hits,
                hit_rate=_rate(bucket_hits, len(bucket)),
            )
        )

    return HorizonStats(
        horizon_days=horizon_days,
        evaluated=len(outcomes),
        directional=len(directional),
        hits=hits,
        hit_rate=_rate(hits, len(directional)),
        hit_rate_ci=wilson_interval(hits, len(directional)),
        # Random calls with the same bullish/bearish mix would hit this often on average.
        expected_hit_rate=round(expected_hits / len(directional), 4) if directional else None,
        # A naive "always bullish" guess would hit this often; the model should beat it.
        base_rate_up=share_up,
        relative_directional=len(with_benchmark),
        relative_hits=relative_hits,
        relative_hit_rate=_rate(relative_hits, len(with_benchmark)),
        relative_hit_rate_ci=wilson_interval(relative_hits, len(with_benchmark)),
        avg_benchmark_return=_mean([o.benchmark for o in outcomes if o.benchmark is not None]),
        by_signal=by_signal,
        by_confidence=by_confidence,
    )


# --- Market-relative track record, split by strategy version ----------------------------------


@dataclass(frozen=True)
class RelativeOutcome:
    """One evaluated signal, seen as a call on the return in excess of SPY."""

    call: str  # outperform / underperform / neutral
    p: float  # probability of outperforming, as stated (or read from v1's direction)
    p_calibrated: float | None  # walk-forward calibrated, when enough history existed
    excess: float  # stock return minus SPY return over the same window
    momentum: str | None  # the momentum baseline's call (sign of the 30-day relative return)


def relative_call_hit(call: str, excess: float) -> bool | None:
    if call == "outperform":
        return excess > 0
    if call == "underperform":
        return excess < 0
    return None


def relative_horizon_stats(
    horizon_days: int, outcomes: list[RelativeOutcome]
) -> RelativeHorizonStats:
    calls = [o for o in outcomes if o.call != "neutral"]
    hits = sum(1 for o in calls if relative_call_hit(o.call, o.excess))
    share_up = _rate(sum(1 for o in outcomes if o.excess > 0), len(outcomes))
    share_down = _rate(sum(1 for o in outcomes if o.excess < 0), len(outcomes))
    chance = {"outperform": share_up, "underperform": share_down}
    expected = round(sum(chance[o.call] or 0.0 for o in calls) / len(calls), 4) if calls else None

    # The momentum baseline judged on exactly the signals the strategy made a call on, so the
    # comparison is like for like.
    with_momentum = [o for o in calls if o.momentum is not None]
    momentum_hits = sum(1 for o in with_momentum if relative_call_hit(o.momentum or "", o.excess))
    # And over every evaluated signal, where momentum always makes a call.
    all_momentum = [o for o in outcomes if o.momentum is not None]
    all_momentum_hits = sum(
        1 for o in all_momentum if relative_call_hit(o.momentum or "", o.excess)
    )

    ys = [o.excess > 0 for o in outcomes]
    raw_p = [o.p for o in outcomes]
    cal_p = [o.p_calibrated if o.p_calibrated is not None else o.p for o in outcomes]
    reliability = reliability_table(cal_p, ys)
    return RelativeHorizonStats(
        horizon_days=horizon_days,
        evaluated=len(outcomes),
        calls=len(calls),
        coverage=_rate(len(calls), len(outcomes)),
        hits=hits,
        hit_rate=_rate(hits, len(calls)),
        hit_rate_ci=wilson_interval(hits, len(calls)),
        expected_hit_rate=expected,
        always_outperform_hit_rate=share_up,
        momentum_on_calls=_rate(momentum_hits, len(with_momentum)),
        momentum_on_calls_n=len(with_momentum),
        momentum_all=_rate(all_momentum_hits, len(all_momentum)),
        momentum_all_ci=wilson_interval(all_momentum_hits, len(all_momentum)),
        momentum_all_n=len(all_momentum),
        avg_excess_on_calls=_mean(
            [o.excess if o.call == "outperform" else -o.excess for o in calls]
        ),
        brier_raw=brier_score(raw_p, ys),
        brier_calibrated=brier_score(cal_p, ys),
        calibrated_share=_rate(
            sum(1 for o in outcomes if o.p_calibrated is not None), len(outcomes)
        ),
        reliability=[ReliabilityBinOut(**vars(b)) for b in reliability],
    )


ABSOLUTE_TO_RELATIVE = {"bullish": "outperform", "bearish": "underperform", "neutral": "neutral"}


def relative_outcome(signal: object, horizon_days: int) -> RelativeOutcome | None:
    """Read a stored signal as a relative call; None while its outcome is unknown.

    Prompt v2 states the relative call and probability directly. Prompt v1 only had an
    absolute direction, so its call and probability are read from that (bullish = outperform),
    which is how its numbers can sit next to v2's on the same metric.
    """
    ret = getattr(signal, f"return_{horizon_days}d")
    bench = getattr(signal, f"benchmark_return_{horizon_days}d")
    if ret is None or bench is None:
        return None
    p = getattr(signal, f"p_outperform_{horizon_days}d")
    call = signal.relative_signal
    if p is None or call is None:
        call = ABSOLUTE_TO_RELATIVE[signal.signal]
        p = v1_probability(signal.signal, signal.confidence)
    rel_30d = (signal.features or {}).get("rel_spy_30d")
    momentum = None
    if rel_30d:
        momentum = "outperform" if rel_30d > 0 else "underperform"
    return RelativeOutcome(
        call=call,
        p=p,
        p_calibrated=getattr(signal, f"p_calibrated_{horizon_days}d"),
        excess=ret - bench,
        momentum=momentum,
    )
