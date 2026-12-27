/** Overview: the executive headline strip (status, coverage, live work, budget, a live failure). */
import { CircleX, LoaderCircle } from 'lucide-react'

import type { PrReviewerSummaryOut } from '@/api/prReviewer'
import { Kicker } from '@/components/run'
import { Time } from '@/components/ui'
import { cn, formatDuration } from '@/lib/format'
import { capPct, coverage, engineShort, guardInfo, plural, pollerHealth, pollerInfo, repoName, routerState, usd } from '@/lib/prReviewer'
import { TONES } from '@/lib/status'

import { GraftMark } from './GraftMark'

const CELL = 'min-w-0 border-t border-l border-border px-4 py-3.5 lg:px-5 lg:py-4'

export function Headline({ d, now }: { d: PrReviewerSummaryOut; now: number }) {
  const p = pollerInfo(d.poller?.state, d.poller?.last_poll_at, now)
  const health = pollerHealth(d.poller)
  const router = routerState(d.engine)
  const cov = coverage(d.orgs)
  const running = d.poller?.running ?? []
  const queued = d.poller?.queued ?? []
  const first = running[0]
  const started = first?.started_at ? Date.parse(first.started_at) : NaN
  const budget = d.budget
  const cap = budget?.monthly_cap_usd ?? null
  const spend = budget?.spend_usd ?? null
  const f = cap && spend != null ? spend / cap : null
  const guard = guardInfo(budget?.guard)
  const fill = f == null ? 0 : Math.min(1, Math.max(0, f))
  const color = f != null && f >= 0.9 ? 'var(--fail)' : f != null && f >= 0.75 ? 'var(--warn)' : 'var(--bar-strong)'
  return (
    <section aria-label="Reviewer at a glance" className="min-w-0 overflow-hidden rounded-[12px] border border-border bg-surface shadow-card">
      {/* -1px offsets hide the outer edge of the cell hairlines, as in KpiRow */}
      <div className="-mt-px -ml-px grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)_minmax(0,1fr)_minmax(0,1.1fr)]">
        <div className={CELL}>
          <Kicker>Reviewer</Kicker>
          <div className="mt-2 flex min-w-0 flex-wrap items-center gap-2">
            <span className="inline-flex h-7 max-w-full min-w-0 items-center gap-2 rounded-full bg-selected pr-3 pl-2.5 text-[13px] font-medium text-fg">
              <span className={cn('h-2 w-2 shrink-0 rounded-full', TONES[p.tone].dot)} aria-hidden />
              <span className={cn('whitespace-nowrap', TONES[p.tone].ink)}>{p.label}</span>
              <span className="text-subtle" aria-hidden>
                ·
              </span>
              <span className="truncate">{engineShort(d.engine, d.model)}</span>
              {router.kind !== 'none' && <GraftMark size={15} title="Graft router" />}
            </span>
          </div>
          <p className="mt-2 flex min-w-0 flex-wrap items-center gap-x-1.5 text-[12px] text-muted">
            {router.kind !== 'none' && <span className="whitespace-nowrap">{router.label}</span>}
            {router.kind !== 'none' && d.poller?.last_poll_at && <span aria-hidden>·</span>}
            {d.poller?.last_poll_at && (
              <span className="whitespace-nowrap">
                polled <Time iso={d.poller.last_poll_at} now={now} />
              </span>
            )}
          </p>
        </div>

        <div className={CELL}>
          <Kicker>Coverage</Kicker>
          <div className="mt-2 text-[20px] leading-7 font-semibold tracking-[-0.02em] text-fg">
            {cov.orgs.length ? (
              <>
                {plural(cov.orgs.length, 'org')}
                {cov.repos != null && <span className="tabular"> · {plural(cov.repos, 'repo')}</span>}
              </>
            ) : (
              <span className="text-muted">—</span>
            )}
          </div>
          {cov.orgs.length > 0 && (
            <p className="mt-1 line-clamp-2 text-[12px] text-muted" title={cov.orgs.map((o) => o.org).join(', ')}>
              {cov.orgs.map((o) => o.org).join(' · ')}
            </p>
          )}
        </div>

        <div className={CELL}>
          <Kicker>Live</Kicker>
          <div className="mt-2 flex items-center gap-2 text-[20px] leading-7 font-semibold tracking-[-0.02em] text-fg">
            {running.length > 0 && <LoaderCircle className="spin h-4 w-4 shrink-0 text-run" aria-hidden />}
            <span className="tabular">
              {running.length} running <span className="text-muted">·</span> {queued.length} queued
            </span>
          </div>
          <p className="mt-1 truncate text-[12px] text-muted">
            {first ? (
              <>
                reviewing {repoName(first.repo)} #{first.pr}
                {Number.isFinite(started) && ` · ${formatDuration(Math.max(0, (now - started) / 1000))}`}
              </>
            ) : queued.length ? (
              'waiting out the 5-minute settle'
            ) : (
              'nothing in flight'
            )}
          </p>
        </div>

        <div className={CELL}>
          <div className="flex items-baseline justify-between gap-3">
            <Kicker>Monthly budget</Kicker>
            {f != null && <span className="tabular text-[12px] font-medium text-fg-2">{capPct(f)} of cap</span>}
          </div>
          {budget ? (
            <>
              <div className="mt-2 flex flex-wrap items-baseline gap-x-1.5">
                <span className="tabular text-[20px] leading-7 font-semibold tracking-[-0.02em] text-fg">{usd(spend)}</span>
                {cap != null && <span className="text-[12.5px] text-muted">of {usd(cap)}</span>}
              </div>
              {cap != null && (
                <div
                  className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-track-strong"
                  role="meter"
                  aria-label="Monthly budget used"
                  aria-valuemin={0}
                  aria-valuemax={cap}
                  aria-valuenow={spend ?? 0}
                >
                  <div className="h-full rounded-full" style={{ width: `${fill * 100}%`, background: color }} />
                </div>
              )}
              {guard.tone !== 'ok' && <p className={cn('mt-1.5 text-[12px] font-medium', TONES[guard.tone].ink)}>{guard.label}</p>}
            </>
          ) : (
            <p className="mt-2 text-[13px] text-muted">Not reported</p>
          )}
        </div>
      </div>
      {health.failing && (
        // Only a failure that is still current: an error followed by a good poll stays on Details.
        <div role="alert" className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 border-t border-border px-4 py-2.5 text-[12.5px] lg:px-5">
          <CircleX className="h-4 w-4 shrink-0 text-fail" aria-hidden />
          <span className="font-medium text-fail-ink">{d.poller?.last_poll_at ? 'Poller failing' : 'Poller has not polled yet'}</span>
          {health.error && (
            <span className="min-w-0 truncate text-muted" title={health.error}>
              {health.error}
            </span>
          )}
          {health.at && (
            <span className="text-subtle">
              <Time iso={health.at} now={now} />
            </span>
          )}
        </div>
      )}
    </section>
  )
}
