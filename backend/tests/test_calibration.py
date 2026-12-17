import random
from datetime import date, timedelta

import pytest

from pipeline.calibration import (
    Observation,
    brier_score,
    fit_or_none,
    platt_fit,
    reliability_table,
    v1_probability,
    walk_forward,
)


def overconfident_sample(n: int, seed: int = 1) -> tuple[list[float], list[bool]]:
    """Probabilities that are twice as far from 0.5 as the truth."""
    rng = random.Random(seed)
    ps, ys = [], []
    for _ in range(n):
        true_p = rng.uniform(0.35, 0.65)
        ps.append(0.5 + 2 * (true_p - 0.5))
        ys.append(rng.random() < true_p)
    return ps, ys


def test_platt_shrinks_overconfident_probabilities() -> None:
    ps, ys = overconfident_sample(4000)
    model = platt_fit(ps, ys)
    assert 0 < model.a < 0.8  # shrinks toward 0.5
    assert model.apply(0.8) < 0.7
    assert brier_score([model.apply(p) for p in ps], ys) < brier_score(ps, ys)


def test_small_samples_fall_back_to_raw() -> None:
    ps, ys = overconfident_sample(30)
    assert fit_or_none(ps, ys, min_samples=50) is None
    assert fit_or_none([0.6] * 60, [True] * 60, min_samples=50) is None  # only one class
    assert fit_or_none(*overconfident_sample(60), min_samples=50) is not None


def test_walk_forward_only_uses_matured_outcomes() -> None:
    start = date(2026, 1, 1)
    ps, ys = overconfident_sample(120)
    observations = [
        Observation(as_of=start + timedelta(days=i), p=p, outcome=y)
        for i, (p, y) in enumerate(zip(ps, ys, strict=True))
    ]
    calibrated = walk_forward(observations, horizon_days=7, min_samples=50)
    # Day i only sees outcomes from days j < i - 7, i.e. i - 7 of them: 50 from day 57 on.
    assert all(c is None for c in calibrated[:57])
    assert all(c is not None for c in calibrated[57:])

    # Changing a later outcome must not change an earlier calibrated value (no look-ahead).
    flipped = list(observations)
    flipped[-1] = Observation(as_of=flipped[-1].as_of, p=flipped[-1].p, outcome=not ys[-1])
    assert walk_forward(flipped, 7, 50)[:-1] == calibrated[:-1]


def test_brier_and_reliability() -> None:
    assert brier_score([], []) is None
    assert brier_score([0.5, 0.5], [True, False]) == 0.25
    table = reliability_table([0.1, 0.15, 0.9, 1.0], [False, True, True, True], bins=5)
    assert (table[0].count, table[0].hit_rate) == (2, 0.5)
    assert (table[4].count, table[4].hit_rate) == (2, 1.0)
    assert table[2].count == 0 and table[2].mean_p is None


@pytest.mark.parametrize(
    ("signal", "confidence", "expected"),
    [("bullish", 0.6, 0.8), ("bearish", 0.6, 0.2), ("neutral", 0.3, 0.5)],
)
def test_v1_probability(signal: str, confidence: float, expected: float) -> None:
    assert v1_probability(signal, confidence) == expected
