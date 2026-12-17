"""Metrics for the offline evaluation: hit rates with honest uncertainty.

Signals made on the same day share the market's move, so they are not independent. Besides
the Wilson interval (which assumes independence and is therefore optimistic), every hit rate
and every difference between strategies gets a bootstrap interval that resamples whole days.
"""

import random
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

from app.stats import wilson_interval
from pipeline.calibration import brier_score

RELATIVE_CALLS = ("outperform", "underperform")


@dataclass(frozen=True)
class Prediction:
    """One strategy's call on one evaluation window."""

    day: date
    call: str  # outperform / underperform / neutral
    p: float | None  # probability of outperforming, if the strategy gives one
    excess: float  # realised return minus SPY's over the window


def hit(pred: Prediction) -> bool | None:
    if pred.call == "outperform":
        return pred.excess > 0
    if pred.call == "underperform":
        return pred.excess < 0
    return None


def hit_rate(preds: Sequence[Prediction]) -> float | None:
    calls = [hit(p) for p in preds if p.call in RELATIVE_CALLS]
    return sum(calls) / len(calls) if calls else None


def chance_rate(preds: Sequence[Prediction]) -> float | None:
    """What random calls with the same outperform/underperform mix would hit on these windows."""
    if not preds:
        return None
    up = sum(1 for p in preds if p.excess > 0) / len(preds)
    down = sum(1 for p in preds if p.excess < 0) / len(preds)
    calls = [p for p in preds if p.call in RELATIVE_CALLS]
    if not calls:
        return None
    return sum(up if p.call == "outperform" else down for p in calls) / len(calls)


def cluster_bootstrap(
    preds: Sequence[Prediction],
    statistic: Callable[[Sequence[Prediction]], float | None],
    *,
    n: int = 2000,
    seed: int = 7,
) -> list[float] | None:
    """95% interval of `statistic`, resampling whole days with replacement."""
    by_day: dict[date, list[Prediction]] = defaultdict(list)
    for p in preds:
        by_day[p.day].append(p)
    days = list(by_day)
    if len(days) < 2:
        return None
    rng = random.Random(seed)
    values = []
    for _ in range(n):
        sample = [p for _ in days for p in by_day[rng.choice(days)]]
        value = statistic(sample)
        if value is not None:
            values.append(value)
    if not values:
        return None
    values.sort()
    return [
        round(values[int(0.025 * len(values))], 4),
        round(values[int(0.975 * len(values)) - 1], 4),
    ]


def paired_difference(
    a: Sequence[Prediction], b: Sequence[Prediction], *, n: int = 2000, seed: int = 11
) -> dict:
    """Hit-rate difference a - b on the same windows, with a day-clustered bootstrap interval.

    Both lists must be aligned window by window. Each strategy is scored on its own calls.
    """
    assert len(a) == len(b)
    pairs = list(zip(a, b, strict=True))

    def diff(sample: Sequence[tuple[Prediction, Prediction]]) -> float | None:
        ra, rb = hit_rate([x for x, _ in sample]), hit_rate([y for _, y in sample])
        return None if ra is None or rb is None else ra - rb

    by_day: dict[date, list[tuple[Prediction, Prediction]]] = defaultdict(list)
    for pa, pb in pairs:
        by_day[pa.day].append((pa, pb))
    days = list(by_day)
    rng = random.Random(seed)
    values = []
    for _ in range(n):
        sample = [pair for _ in days for pair in by_day[rng.choice(days)]]
        value = diff(sample)
        if value is not None:
            values.append(value)
    point = diff(pairs)
    values.sort()
    ci = (
        [round(values[int(0.025 * len(values))], 4), round(values[int(0.975 * len(values)) - 1], 4)]
        if values
        else None
    )
    return {
        "difference": round(point, 4) if point is not None else None,
        "ci": ci,
        "significant": bool(ci and (ci[0] > 0 or ci[1] < 0)),
    }


def summarise(preds: Sequence[Prediction]) -> dict:
    calls = [p for p in preds if p.call in RELATIVE_CALLS]
    hits = sum(1 for p in calls if hit(p))
    with_p = [p for p in preds if p.p is not None]
    directed = [p.excess if p.call == "outperform" else -p.excess for p in calls]
    rate = hit_rate(preds)
    return {
        "windows": len(preds),
        "days": len({p.day for p in preds}),
        "calls": len(calls),
        "coverage": round(len(calls) / len(preds), 4) if preds else None,
        "hits": hits,
        "hit_rate": round(rate, 4) if rate is not None else None,
        "wilson_ci": wilson_interval(hits, len(calls)),
        "day_bootstrap_ci": cluster_bootstrap(preds, hit_rate),
        "chance": round(c, 4) if (c := chance_rate(preds)) is not None else None,
        "avg_excess_in_call_direction": round(sum(directed) / len(directed), 5)
        if directed
        else None,
        "brier": brier_score([p.p for p in with_p], [p.excess > 0 for p in with_p]),
    }
