import { Link } from 'react-router-dom'
import { AsyncState } from '../components/AsyncState'
import { HitMark, SignalBadge } from '../components/Badges'
import { VersionStats } from '../components/VersionStats'
import type { HorizonStats, SignalType, TrackRecord as TrackRecordData } from '../lib/api'
import { isHit, pct, price, rate, shortDate } from '../lib/format'
import { useApi } from '../lib/useApi'
import { useRowLink } from '../lib/useRowLink'

const SIGNAL_TYPES: SignalType[] = ['bullish', 'bearish', 'neutral']

function interval(ci: number[] | null): string | null {
  return ci ? `${rate(ci[0])}–${rate(ci[1])}` : null
}

function HitRateCard({ stats }: { stats: HorizonStats }) {
  const ci = interval(stats.hit_rate_ci)
  return (
    <section className="card hero-card">
      <h2 className="card-title">{stats.horizon_days}-day hit rate</h2>
      <div className="hero-number">{rate(stats.hit_rate)}</div>
      {ci && (
        <p
          className="muted small"
          title="95% Wilson confidence interval: with this few signals the true rate could be anywhere in this range"
        >
          95% CI {ci}
        </p>
      )}
      <p className="muted">
        {stats.directional > 0
          ? `${stats.hits} of ${stats.directional} bullish/bearish signals moved the right way`
          : 'No evaluated bullish/bearish signals yet'}
        {stats.evaluated > stats.directional &&
          ` · ${stats.evaluated - stats.directional} neutral excluded`}
      </p>
      <dl className="mini-stats">
        <div>
          <dt title="What random calls with the same bullish/bearish mix would hit in this market">
            By chance
          </dt>
          <dd>{rate(stats.expected_hit_rate)}</dd>
        </div>
        <div>
          <dt title="How often a naive 'always bullish' guess would have hit">Always bullish</dt>
          <dd>{rate(stats.base_rate_up)}</dd>
        </div>
        <div>
          <dt title="Bullish calls that beat SPY and bearish calls that lagged it">vs SPY</dt>
          <dd>
            {rate(stats.relative_hit_rate)}
            {stats.relative_directional > 0 && (
              <span className="muted"> ({stats.relative_directional})</span>
            )}
          </dd>
        </div>
        <div>
          <dt>SPY avg return</dt>
          <dd>{pct(stats.avg_benchmark_return, 2)}</dd>
        </div>
      </dl>
    </section>
  )
}

function BySignalType({ horizons }: { horizons: HorizonStats[] }) {
  // Only horizons with data; a column of dashes says nothing.
  const shown = horizons.filter((h) => h.evaluated > 0)
  const columns = shown.length > 0 ? shown : horizons.slice(0, 1)
  return (
    <section className="card">
      <h2 className="card-title">By signal type</h2>
      <p className="muted small">
        "By chance" is what a random call of that type would hit in the same market (the share of
        stocks that rose, or fell). "vs SPY" is the average return above the market over the same
        days. A real edge shows up in both, not just in a rising market.
      </p>
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th>Signal</th>
              {columns.map((h) => [
                <th key={`${h.horizon_days}-hit`} className="num">
                  {h.horizon_days}d hit rate
                </th>,
                <th key={`${h.horizon_days}-chance`} className="num">
                  by chance
                </th>,
                <th key={`${h.horizon_days}-ret`} className="num">
                  avg return (n)
                </th>,
                <th key={`${h.horizon_days}-ex`} className="num">
                  vs SPY
                </th>,
              ])}
            </tr>
          </thead>
          <tbody>
            {SIGNAL_TYPES.map((type) => (
              <tr key={type}>
                <td>
                  <SignalBadge signal={type} />
                </td>
                {columns.map((h) => {
                  const t = h.by_signal[type]
                  return [
                    <td key={`${h.horizon_days}-hit`} className="num">
                      {rate(t.hit_rate)}
                    </td>,
                    <td key={`${h.horizon_days}-chance`} className="num muted">
                      {rate(t.expected_hit_rate)}
                    </td>,
                    <td key={`${h.horizon_days}-ret`} className="num">
                      {pct(t.avg_return, 2)} <span className="muted">({t.count})</span>
                    </td>,
                    <td key={`${h.horizon_days}-ex`} className="num">
                      {pct(t.avg_excess_return, 2)}
                    </td>,
                  ]
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}

function ByConfidence({ horizons }: { horizons: HorizonStats[] }) {
  const buckets = horizons[0]?.by_confidence.map((b) => b.bucket) ?? []
  return (
    <section className="card">
      <h2 className="card-title">Hit rate by model confidence</h2>
      <p className="muted small">
        If confidence means anything, higher buckets should hit more often.
      </p>
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th>Confidence</th>
              {horizons.map((h) => (
                <th key={h.horizon_days} className="num">
                  {h.horizon_days}d hit rate (n)
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {buckets.map((bucket, i) => (
              <tr key={bucket}>
                <td className="mono">{bucket}</td>
                {horizons.map((h) => (
                  <td key={h.horizon_days} className="num">
                    {rate(h.by_confidence[i].hit_rate)}{' '}
                    <span className="muted">({h.by_confidence[i].count})</span>
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}

function Content({ data }: { data: TrackRecordData }) {
  const rowLink = useRowLink()
  return (
    <div className="stack">
      <div className="page-head">
        <h1>Track record</h1>
        <p className="muted">
          Every signal is checked 7 and 30 calendar days later against the first available close.
          A bullish signal hits if the price went up; a bearish one hits if it went down. Neutral
          signals are not counted. {data.total_signals} signals recorded so far.
          {data.overlapping_excluded > 0 &&
            ` ${data.overlapping_excluded} are left out of the numbers because a newer signal measures the same price window (for example a weekend run and the following Monday).`}
        </p>
      </div>
      <VersionStats versions={data.versions ?? []} />
      <h2 className="section-title">Absolute direction (the original metric)</h2>
      <p className="muted small">
        Kept for continuity: did the price go up after a bullish signal, down after a bearish one?
        In a falling or rising market this mostly measures the market, which is why the
        market-relative numbers above are the primary metric.
      </p>
      <div className="grid-2">
        {data.horizons.map((h) => (
          <HitRateCard key={h.horizon_days} stats={h} />
        ))}
      </div>
      <BySignalType horizons={data.horizons} />
      <ByConfidence horizons={data.horizons} />
      <section className="card">
        <h2 className="card-title">Evaluated signals</h2>
        {data.recent_evaluated.length === 0 ? (
          <p className="muted">
            Nothing evaluated yet. The first results appear 7 days after the first run.
          </p>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Ticker</th>
                  <th>Signal</th>
                  <th className="num">Conf.</th>
                  <th className="num">Price</th>
                  <th className="num">7d</th>
                  <th className="num" title="7-day return of SPY over the same days">
                    SPY 7d
                  </th>
                  <th>Hit</th>
                  <th className="num">30d</th>
                  <th>Hit</th>
                </tr>
              </thead>
              <tbody>
                {data.recent_evaluated.map((s) => (
                  <tr
                    key={s.id}
                    {...rowLink(`/tickers/${s.ticker}`)}
                    title={
                      s.overlaps_newer
                        ? 'Not counted: a newer signal measures the same price window'
                        : `Open ${s.ticker} details`
                    }
                  >
                    <td className={s.overlaps_newer ? 'overlap' : undefined}>
                      {shortDate(s.as_of_date)}
                      {s.overlaps_newer && <span className="tag overlap-tag">not counted</span>}
                    </td>
                    <td>
                      <Link to={`/tickers/${s.ticker}`} className="ticker-link">
                        {s.ticker}
                      </Link>
                    </td>
                    <td>
                      <SignalBadge signal={s.signal} />
                    </td>
                    <td className="num">{rate(s.confidence)}</td>
                    <td className="num">{price(s.price_at_signal)}</td>
                    <td className="num">{pct(s.return_7d)}</td>
                    <td className="num muted">{pct(s.benchmark_return_7d)}</td>
                    <td>
                      <HitMark hit={isHit(s.signal, s.return_7d)} />
                    </td>
                    <td className="num">{pct(s.return_30d)}</td>
                    <td>
                      <HitMark hit={isHit(s.signal, s.return_30d)} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}

export function TrackRecord() {
  const state = useApi<TrackRecordData>('/stats/track-record')
  return <AsyncState state={state}>{(data) => <Content data={data} />}</AsyncState>
}
