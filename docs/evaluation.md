# Evaluation: does the LLM add anything?

*Run 2026-12-17: 650 seven-day windows, 275 thirty-day windows, 626 prompt-v2 calls
(817k input + 215k output tokens, $0.19). Raw numbers: [evaluation-results.json](evaluation-results.json).*

**Bottom line: no strategy that uses the LLM beats a free momentum rule.** Prompt v2, which only
sees news from before the price close, has no measurable skill. On the final test window it
is significantly *worse* than momentum. Prompt v1's better-looking numbers come from momentum
and, very likely, from news published after the close it was scored from.

Reproduce everything with:

```bash
cd backend
python -m evaluation.replay --dry-run   # windows, news coverage, cost estimate
python -m evaluation.replay             # runs prompt v2 (~$0.19), writes docs/evaluation-results.json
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

## Results

Hit rate = share of outperform/underperform calls that matched the sign of the return in
excess of SPY. CI = 95% interval from a bootstrap over whole days. Chance = what random calls
with the same mix would score on the same windows. Brier = mean squared error of the
probability (0.250 = always saying 50%).

### 7 days, final test window (Nov 23 onward: 275 windows, 11 days), the headline

| Strategy | Calls (coverage) | Hit rate | 95% CI | Chance | Edge per call | Brier |
|---|---|---|---|---|---|---|
| **momentum** | 275 (100%) | **53.8%** | 45.5–61.5% | 50.0% | +0.30% | – |
| ensemble (v2 + momentum) | 275 (100%) | 53.8% | 47.6–59.6% | 49.8% | +0.67% | 0.250 |
| llm_v1 (as stored) | 105 (38%) | 49.5% | 42.1–57.8% | 50.1% | +0.29% | 0.289 |
| llm_v2 calibrated | 203 (74%) | 48.8% | 43.9–53.3% | 49.6% | +0.05% | 0.253 |
| llm_v2 | 203 (74%) | 47.3% | 39.6–54.9% | 50.1% | −0.64% | 0.259 |
| always outperform | 275 (100%) | 49.5% | 45.8–53.1% | 49.5% | −0.11% | – |

Paired differences on the same windows (day-clustered 95% CI):

| Comparison | Difference | 95% CI | Verdict |
|---|---|---|---|
| v2 − momentum | −6.5 pts | −11.8 to −1.1 | **significantly worse** |
| v2 − v1 | −2.2 pts | −7.7 to +3.0 | not significant |
| v2 calibrated − v2 | +1.5 pts | −5.6 to +9.2 | not significant |
| ensemble − v2 | +6.5 pts | −0.8 to +13.6 | not significant |
| ensemble − momentum | 0.0 pts | −4.4 to +4.4 | not significant |
| v1 − momentum | −4.3 pts | −11.2 to +2.8 | not significant |

### 7 days, all windows (650 windows, 26 days)

| Strategy | Calls (coverage) | Hit rate | 95% CI | Chance | Brier |
|---|---|---|---|---|---|
| **momentum** | 649 (100%) | **56.7%** | 50.7–62.3% | 50.2% | – |
| llm_v1 | 285 (44%) | 54.4% | 47.8–61.1% | 50.0% | 0.283 |
| always outperform | 650 (100%) | 51.4% | 48.5–54.2% | 51.4% | – |
| ensemble | 583 (90%) | 51.3% | 47.1–55.6% | 50.7% | 0.258 |
| llm_v2 | 450 (69%) | 50.7% | 44.9–56.1% | 49.9% | 0.255 |
| llm_v2 calibrated | 450 (69%) | 49.1% | 44.9–53.5% | 50.9% | 0.256 |

v2 − momentum: −6.0 pts (CI −11.1 to −1.3), significant. v1 − momentum: −2.3 pts (−7.0 to +2.6).

### 30 days (275 windows, 11 days; all before the split, so there is no separate test window)

| Strategy | Calls (coverage) | Hit rate | 95% CI | Chance | Edge per call | Brier |
|---|---|---|---|---|---|---|
| llm_v1 | 134 (49%) | 65.7% | 59.3–72.3% | 50.7% | +3.14% | 0.250 |
| **momentum** | 275 (100%) | 64.4% | 60.0–68.7% | 50.6% | +2.18% | – |
| always outperform | 275 (100%) | 53.5% | 49.8–57.8% | 53.5% | −1.58% | – |
| llm_v2 | 173 (63%) | 52.6% | 45.3–59.0% | 49.9% | +1.22% | 0.249 |

v2 − momentum: −11.8 pts (CI −21.2 to −2.8). v2 − v1: −13.1 pts (−23.7 to −3.2). Both
significant. Calibration and the ensemble have no 30-day data here: walk-forward fitting needs
50 matured 30-day outcomes before a window, and 11 signal days never provide them, so both
fall back to raw v2.

## What it means

1. **No version of the LLM beats momentum.** Momentum is the best strategy on every slice, and v2 is significantly worse than it on the test window (−6.5 points) and over the whole period.
2. **v2 has no measurable skill.** On the test window it hits 47% against 50% by chance; over everything it is 51% against 50%. Its probabilities are close to uninformative: Brier 0.255–0.259 against 0.250 for always saying 50%. That is better than v1's overconfident 0.283–0.289, but only because v2 says less.
3. **v1 isn't better either, and its 30-day number isn't what it looks like.** v1 matches momentum (they make similar calls in a market where losers kept losing) and had a look-ahead advantage: most of its news was published after the close it was scored from. When the same model is limited to news published before that close (v2), the 30-day hit rate falls from 66% to 53%. That gap is the clearest sign the old edge was not forecasting skill.
4. **Two-thirds of the news is noise.** v2 classified 66% of the items it was given as not really about the company, generic commentary, or speculation. Headlines from free RSS feeds are a thin input.
5. **Calibration doesn't rescue it.** Walk-forward Platt scaling moves the Brier score only slightly (0.259 → 0.253 on the test window): there is little signal to calibrate.
6. **Is momentum itself real?** It beats chance clearly over all windows (56.7%, CI 50.7–62.3%), but on the test window alone its interval reaches down to 45.5%. 26 days of one falling market can't settle that.

## Decisions, by the rules fixed in advance

- **Live prompt: v2 stays the default.** The rule was: not worse than v1 on the test window. It isn't (−2.2 points, not significant), and it removes the look-ahead, so its live track record will be honest. It is **not** an improvement in skill, and the project says so.
- **Is v2 an improvement? No.** It doesn't beat chance or momentum.
- **Ensemble: not shipped.** It ties momentum on the test window (0.0 points) and doesn't significantly beat v2, so it fails the "beat both" rule. It stays an offline experiment.
- **Next steps.** If the goal is accuracy, momentum should be the default signal, with the LLM used to explain and to flag news events rather than to pick direction. That needs a few more months of out-of-sample data before claiming anything. Better inputs (full articles, earnings calendars, filings) are the other lever.

## Limitations

- **A short period in one market regime.** 26 signal days, a falling S&P 500. Day-clustered intervals are wide for a reason.
- **The model may know the period.** If its training data covers late 2026, it could recognise events. The prompt forbids outside knowledge, but that can't be verified. v1 had the same exposure.
- **News coverage is what the pipeline happened to store** (the newest items per run). Pre-close news is therefore thinner than a full archive would give.
- **Earnings dates** are left out of the replayed features (no point-in-time history); live v2 signals include them when yfinance has them.
