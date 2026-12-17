# Evaluation: does the LLM add anything?

*Status, 2026-12-17: the model-free comparison is complete. The prompt-v2 replay has not run
yet: the OpenAI key used locally expired mid-run, so all 650 v2 calls were refused (nothing was
charged). The v2 rows below say "pending" and are filled in by re-running the replay; no v2
result is claimed here.*

Reproduce everything with:

```bash
cd backend
python -m evaluation.replay --dry-run   # windows, news coverage, cost estimate
python -m evaluation.replay             # runs prompt v2 (~$0.22), writes docs/evaluation-results.json
python -m evaluation.show               # the tables below
```

## Question and metric

Can the signals tell which stocks will **beat the S&P 500 (SPY)** over the next 7 and 30
days? The primary metric is the hit rate of outperform/underperform calls on the return in
excess of SPY. The absolute direction used before mostly measures the market: SPY fell about
4.5% in the period, which made every bullish call look bad.

A strategy only shows skill if it beats, on the same windows and by more than the noise:

- **chance**: random calls with the same outperform/underperform mix;
- **always outperform**;
- **momentum**: back whatever beat SPY over the last 30 days. It costs nothing, so the LLM only adds value if it beats this.

## How the test is kept honest

- **Windows.** One window per (ticker, price close), the newest signal per window: 650 windows with a 7-day outcome over 26 signal days (Nov 2–Dec 9, 2026), 275 with a 30-day outcome over 11 days.
- **No look-ahead in the inputs.** Prices go only up to the close the outcome is measured from. News must be published before that close *and* already stored when the original signal was created (`fetched_at <= created_at`).
- **Outcomes.** From that close to the first close on or after `as_of + N` days, minus SPY over the same dates, from freshly downloaded prices.
- **Fixed up front.** The prompt, the 0.5 decision threshold, the minimum of 50 matured outcomes for calibration and for the ensemble, and the split date (Nov 23) were all set before looking at any result. The final test window (Nov 23 onward, 275 seven-day windows) is not used to choose anything. Calibration and the ensemble are fitted walk-forward on outcomes that had matured before each window.
- **Honest intervals.** Same-day signals share the market's move, so they aren't independent. Every hit rate has a Wilson interval (which assumes independence, so it is too narrow) and a bootstrap interval that resamples whole days. Differences between strategies are paired on the same windows and also bootstrapped by day.

## A data problem found along the way

Production data showed that **almost all news the model saw was published after the close
that its outcome is measured from**. For AAPL on Dec 16, 16 of 16 items came after the close;
most other days had 6–8 of 8. Part of the move being scored was already in the headlines, so
v1's numbers are, if anything, flattering. The new pipeline only uses news from before that
close (see `pipeline/collectors/news.py`), and so does this replay for v2.

## Results so far (model-free strategies)

### 7 days, all windows (650 windows, 26 days)

| Strategy | Calls (coverage) | Hit rate | 95% CI (day bootstrap) | Chance | Edge per call | Brier |
|---|---|---|---|---|---|---|
| llm_v1 (as stored) | 285 (44%) | 54.4% | 47.8–61.1% | 50.0% | +0.47% | 0.283 |
| momentum | 649 (100%) | **56.7%** | 50.7–62.3% | 50.2% | +0.41% | – |
| always outperform | 650 (100%) | 51.4% | 48.5–54.2% | 51.4% | −0.20% | – |
| llm_v2 / calibrated / ensemble | *pending* | | | | | |

**v1 − momentum, same windows: −2.3 points (95% CI −7.0 to +2.6), not significant.**

### 7 days, final test window only (Nov 23 onward: 275 windows, 11 days)

| Strategy | Calls | Hit rate | 95% CI (day bootstrap) | Chance |
|---|---|---|---|---|
| llm_v1 | 105 (38%) | 49.5% | 42.1–57.8% | 50.1% |
| momentum | 275 | 53.8% | 45.5–61.5% | 50.0% |
| always outperform | 275 | 49.5% | 45.8–53.1% | 49.5% |

v1 − momentum: −4.3 points (CI −11.2 to +2.8), not significant.

### 30 days (275 windows, 11 days; all before the split, so there is no test window yet)

| Strategy | Calls (coverage) | Hit rate | 95% CI (day bootstrap) | Chance | Edge per call | Brier |
|---|---|---|---|---|---|---|
| llm_v1 | 134 (49%) | 65.7% | 59.3–72.3% | 50.7% | +3.14% | 0.250 |
| momentum | 275 (100%) | 64.4% | 60.0–68.7% | 50.6% | +2.18% | – |
| always outperform | 275 (100%) | 53.5% | 49.8–57.8% | 53.5% | −1.58% | – |

v1 − momentum: +1.3 points (CI −6.6 to +9.1), not significant. v1 beats always-outperform
(+12.2 points, CI +5.3 to +19.8), but so does momentum.

## What this means so far

1. **The old model does not beat momentum.** Its 7-day hit rate of 54% sits at the momentum baseline (57%) and inside the noise. On the untouched test window it is a coin flip (49.5%).
2. **The 30-day "edge" is momentum.** v1 and momentum hit about 65% at 30 days, well above chance, but they agree with each other: in a period where losers kept losing, any signal that leans on recent relative performance looks good. This also explains the one strong-looking cell on the live site (bearish calls at 30 days). With 11 days of signals there is no separate 30-day test window yet, so it can't be confirmed out of sample.
3. **v1's confidence is not informative.** Its 7-day Brier score (0.283) is worse than always saying 50% (0.250).
4. **Honest conclusion so far: no evidence that the LLM adds value over a free momentum rule.** Whether prompt v2 changes that is the open question below.

## Prompt v2: pending

To be filled in by `python -m evaluation.replay` with a working key. The decision rules are
fixed now:

- **v2 replaces v1** as the live default only if it is not worse than v1 on the test window. It is already live in the code because it fixes the look-ahead, which is a correctness fix rather than a performance claim.
- **v2 counts as an improvement** only if its test-window hit rate beats both chance and momentum by more than the paired, day-clustered 95% interval.
- **The ensemble ships only if** it beats both v2 and momentum on the test window by more than that interval. Otherwise it stays an offline experiment.

## Limitations

- **A short period in one market regime.** 26 signal days, a falling S&P 500. Day-clustered intervals are wide for a reason.
- **The model may know the period.** If its training data covers late 2026, it could recognise events. The prompt forbids outside knowledge, but that can't be verified. v1 had the same exposure.
- **News coverage is what the pipeline happened to store** (the newest items per run). Pre-close news is therefore thinner than a full archive would give.
- **Earnings dates** are left out of the replayed features (no point-in-time history); live v2 signals include them when yfinance has them.
