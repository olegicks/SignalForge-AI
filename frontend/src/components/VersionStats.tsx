import type { RelativeHorizonStats, VersionStats as VersionStatsData } from '../lib/api'
import { pct, rate, shortDate } from '../lib/format'

function interval(ci: number[] | null): string {
  return ci ? `${rate(ci[0])}–${rate(ci[1])}` : '—'
}

function brier(value: number | null): string {
  return value === null ? '—' : value.toFixed(3)
}

/** Is the strategy better than the momentum baseline on the same calls, beyond the noise? */
function verdict(h: RelativeHorizonStats): string {
  if (h.hit_rate === null || h.hit_rate_ci === null) return 'Not enough evaluated calls yet.'
  const baselines = [h.expected_hit_rate, h.momentum_on_calls].filter((v): v is number => v !== null)
  const best = baselines.length ? Math.max(...baselines) : null
  if (best === null) return 'No baseline to compare with yet.'
  if (h.hit_rate_ci[0] > best) return 'Beats chance and momentum beyond the 95% interval.'
  if (h.hit_rate_ci[1] < best) return 'Worse than a simple baseline.'
  return 'Within the noise: no evidence of an edge over the baselines yet.'
}

function HorizonBlock({ h }: { h: RelativeHorizonStats }) {
  const filled = h.reliability.filter((b) => b.count > 0)
  return (
    <div className="version-horizon">
      <h3 className="sources-title">{h.horizon_days}-day excess return vs SPY</h3>
      <div className="hero-number small-hero">{rate(h.hit_rate)}</div>
      <p className="muted small">
        95% CI {interval(h.hit_rate_ci)} · {h.hits} of {h.calls} calls · coverage{' '}
        {rate(h.coverage)} of {h.evaluated} signals
      </p>
      <dl className="mini-stats">
        <div>
          <dt title="Random calls with the same outperform/underperform mix">By chance</dt>
          <dd>{rate(h.expected_hit_rate)}</dd>
        </div>
        <div>
          <dt title="Sign of the 30-day return relative to SPY, judged on the same calls">
            Momentum (same calls)
          </dt>
          <dd>
            {rate(h.momentum_on_calls)}
            {h.momentum_on_calls_n > 0 && <span className="muted"> ({h.momentum_on_calls_n})</span>}
          </dd>
        </div>
        <div>
          <dt>Always outperform</dt>
          <dd>{rate(h.always_outperform_hit_rate)}</dd>
        </div>
        <div>
          <dt title="Average excess return in the direction of the call">Edge per call</dt>
          <dd>{pct(h.avg_excess_on_calls, 2)}</dd>
        </div>
        <div>
          <dt title="Mean squared error of the probability; 0.250 = always saying 50%">
            Brier raw / calibrated
          </dt>
          <dd>
            {brier(h.brier_raw)} / {brier(h.brier_calibrated)}
          </dd>
        </div>
      </dl>
      <p className="small verdict">{verdict(h)}</p>
      {filled.length > 0 && (
        <details className="reliability">
          <summary className="small">Calibration table</summary>
          <table className="table">
            <thead>
              <tr>
                <th>Predicted</th>
                <th className="num">Signals</th>
                <th className="num">Avg predicted</th>
                <th className="num">Actually beat SPY</th>
              </tr>
            </thead>
            <tbody>
              {filled.map((b) => (
                <tr key={b.low}>
                  <td className="mono">
                    {b.low.toFixed(1)}–{b.high.toFixed(1)}
                  </td>
                  <td className="num">{b.count}</td>
                  <td className="num">{rate(b.mean_p)}</td>
                  <td className="num">{rate(b.hit_rate)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
    </div>
  )
}

export function VersionStats({ versions }: { versions: VersionStatsData[] }) {
  if (versions.length === 0) return null
  return (
    <section className="card">
      <h2 className="card-title">Beating the market, by strategy version</h2>
      <p className="muted small">
        The primary metric: did the stock beat SPY in the direction the signal said? A signal only
        shows skill if it beats chance and the momentum baseline (keep backing whatever beat SPY
        over the last 30 days) on the same calls, by more than the confidence interval. Prompt v1
        only gave an absolute direction, so it is read as bullish = outperform.
      </p>
      <div className="versions">
        {versions.map((v) => (
          <div key={v.strategy} className="version">
            <div className="card-head">
              <strong className="mono">{v.strategy}</strong>
              <span className="muted small">
                prompt {v.prompt_version} · {v.signals} signals
                {v.first_date && v.last_date
                  ? ` · ${shortDate(v.first_date)} – ${shortDate(v.last_date)}`
                  : ''}
              </span>
            </div>
            <div className="grid-2">
              {v.horizons.map((h) => (
                <HorizonBlock key={h.horizon_days} h={h} />
              ))}
            </div>
          </div>
        ))}
      </div>
    </section>
  )
}
