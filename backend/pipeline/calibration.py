"""Turning self-reported probabilities into calibrated ones, and measuring calibration.

The model's own probabilities are not calibrated (the first months showed confident calls
hitting less often than unsure ones). Platt scaling fits p_cal = sigmoid(a * logit(p) + b) on
past signals whose outcome is already known. It is always fitted walk-forward: a signal is
only ever calibrated with outcomes that had matured before it was made. With fewer than
`min_samples` matured outcomes there is no fit and the raw probability is used.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

EPS = 1e-4


def logit(p: float) -> float:
    p = min(max(p, EPS), 1 - EPS)
    return math.log(p / (1 - p))


def sigmoid(x: float) -> float:
    if x >= 0:
        return 1 / (1 + math.exp(-x))
    e = math.exp(x)
    return e / (1 + e)


@dataclass(frozen=True)
class PlattModel:
    a: float
    b: float
    n: int

    def apply(self, p: float) -> float:
        return round(sigmoid(self.a * logit(p) + self.b), 4)


def platt_fit(probabilities: Sequence[float], outcomes: Sequence[bool]) -> PlattModel:
    """Fit Platt scaling by Newton's method on the log loss, with a little L2 on `a - 1` and
    `b` so tiny samples stay close to the identity instead of over-fitting."""
    xs = [logit(p) for p in probabilities]
    ys = [1.0 if y else 0.0 for y in outcomes]
    a, b, ridge = 1.0, 0.0, 1.0
    for _ in range(50):
        g_a = ridge * (a - 1)
        g_b = ridge * b
        h_aa = h_bb = ridge
        h_ab = 0.0
        for x, y in zip(xs, ys, strict=True):
            q = sigmoid(a * x + b)
            w = q * (1 - q)
            g_a += (q - y) * x
            g_b += q - y
            h_aa += w * x * x
            h_ab += w * x
            h_bb += w
        det = h_aa * h_bb - h_ab * h_ab
        if abs(det) < 1e-12:
            break
        step_a = (h_bb * g_a - h_ab * g_b) / det
        step_b = (h_aa * g_b - h_ab * g_a) / det
        a, b = a - step_a, b - step_b
        if abs(step_a) < 1e-7 and abs(step_b) < 1e-7:
            break
    return PlattModel(a=a, b=b, n=len(xs))


def fit_or_none(
    probabilities: Sequence[float], outcomes: Sequence[bool], min_samples: int
) -> PlattModel | None:
    """A fitted model, or None when the sample is too small (or has only one outcome class)."""
    if len(probabilities) < min_samples or len(set(outcomes)) < 2:
        return None
    return platt_fit(probabilities, outcomes)


@dataclass(frozen=True)
class Observation:
    as_of: date
    p: float
    outcome: bool | None  # None while the outcome is not known yet


def walk_forward(
    observations: Sequence[Observation], horizon_days: int, min_samples: int
) -> list[float | None]:
    """Calibrated probability for each observation, using only outcomes matured before it.

    An outcome counts as known for signals made after `as_of + horizon_days` (its target date).
    Returns None where too little history existed; callers then fall back to the raw value.
    """
    calibrated: list[float | None] = []
    for current in observations:
        history = [
            o
            for o in observations
            if o.outcome is not None and o.as_of + timedelta(days=horizon_days) < current.as_of
        ]
        model = fit_or_none([o.p for o in history], [bool(o.outcome) for o in history], min_samples)
        calibrated.append(model.apply(current.p) if model else None)
    return calibrated


def brier_score(probabilities: Sequence[float], outcomes: Sequence[bool]) -> float | None:
    """Mean squared error of the probabilities; 0.25 is what always saying 0.5 scores."""
    if not probabilities:
        return None
    total = sum(
        (p - (1.0 if y else 0.0)) ** 2 for p, y in zip(probabilities, outcomes, strict=True)
    )
    return round(total / len(probabilities), 4)


@dataclass(frozen=True)
class ReliabilityBin:
    low: float
    high: float
    count: int
    mean_p: float | None
    hit_rate: float | None


def reliability_table(
    probabilities: Sequence[float], outcomes: Sequence[bool], bins: int = 5
) -> list[ReliabilityBin]:
    """Predicted vs observed frequency per probability bin. Calibrated means they match."""
    table = []
    for i in range(bins):
        low, high = i / bins, (i + 1) / bins
        members = [
            (p, y)
            for p, y in zip(probabilities, outcomes, strict=True)
            if low <= p < high or (i == bins - 1 and p == 1.0)
        ]
        n = len(members)
        table.append(
            ReliabilityBin(
                low=low,
                high=high,
                count=n,
                mean_p=round(sum(p for p, _ in members) / n, 4) if n else None,
                hit_rate=round(sum(1 for _, y in members if y) / n, 4) if n else None,
            )
        )
    return table


def v1_probability(signal: str, confidence: float) -> float:
    """Prompt v1 had no probability; read its direction and confidence as one, for comparison.

    bullish -> 0.5 + c/2, bearish -> 0.5 - c/2, neutral -> 0.5.
    """
    if signal == "bullish":
        return round(0.5 + confidence / 2, 4)
    if signal == "bearish":
        return round(0.5 - confidence / 2, 4)
    return 0.5
