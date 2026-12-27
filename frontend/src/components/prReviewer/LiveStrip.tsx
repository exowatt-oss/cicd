/** Details tab: the full status strip (reviewer, budget, now) and the stale-answer notice. */
import { Clock, LoaderCircle, TriangleAlert } from 'lucide-react'

import type { PrReviewerSummaryOut, PrrActive, PrrBudget } from '@/api/prReviewer'
import { Kicker } from '@/components/run'
import { ExtLink, Tag, Time } from '@/components/ui'
import { cn, formatAbsolute, formatDuration, formatRelative } from '@/lib/format'
import {
  capPct,
  engineDetail,
  guardInfo,
  isPlaceholderOrg,
  kindLabel,
  modelLabel,
  plural,
  pollerHealth,
  pollerInfo,
  shortDate,
  usd,
  versionLabel,
} from '@/lib/prReviewer'

import { PrRef, ToneLabel } from './shared'

/** The reviewer is unreachable and this is its last good answer: glyph + words, no tinted box. */
export function StaleNotice({ d, now }: { d: PrReviewerSummaryOut; now: number }) {
  return (
    <p className="flex min-w-0 items-start gap-2 text-[12.5px] text-muted">
      <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0 text-warn" aria-hidden />
      <span className="min-w-0 break-words">
        <span className="font-medium text-warn-ink">Reviewer API unavailable.</span> Showing figures from{' '}
        {formatRelative(d.fetched_at, now)}. {d.problem?.detail}
      </span>
    </p>
  )
}

export function LiveStrip({ d, now }: { d: PrReviewerSummaryOut; now: number }) {
  return (
    <section
      aria-label="Reviewer status"
      className="grid min-w-0 overflow-hidden rounded-[12px] border border-border bg-surface shadow-card lg:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)_minmax(0,1.15fr)]"
    >
      <ReviewerCell d={d} now={now} />
      <BudgetCell budget={d.budget} />
      <NowCell running={d.poller?.running ?? []} queued={d.poller?.queued ?? []} now={now} />
    </section>
  )
}

function ReviewerCell({ d, now }: { d: PrReviewerSummaryOut; now: number }) {
  const p = pollerInfo(d.poller?.state, d.poller?.last_poll_at, now)
  const health = pollerHealth(d.poller)
  const eng = engineDetail(d.engine)
  return (
    <div className="min-w-0 p-4 lg:p-5">
      <Kicker>Reviewer</Kicker>
      <div className="mt-2 flex flex-wrap items-center gap-x-2.5 gap-y-1">
        <ToneLabel tone={p.tone} label={p.label} />
        {d.poller?.last_poll_at && (
          <span className="text-[12px] text-muted">
            last poll <Time iso={d.poller.last_poll_at} now={now} />
          </span>
        )}
      </div>
      <div className="mt-3 text-[15px] leading-5 font-semibold tracking-[-0.01em] text-fg">
        {d.engine?.label || modelLabel(d.model, d.effort)}
      </div>
      {eng.detail && <div className="mt-0.5 text-[12px] break-words text-muted">{eng.detail}</div>}
      {eng.note && <div className="mt-0.5 text-[12px] break-words text-muted">{eng.note}</div>}
      {d.version && (
        <div className="mt-0.5 text-[12px] text-muted">
          Version <span className="mono text-[11.5px] text-fg-2">{versionLabel(d.version)}</span>
        </div>
      )}
      {d.orgs.length > 0 && (
        <ul className="mt-3 space-y-1 text-[12.5px]">
          {d.orgs.map((o) =>
            isPlaceholderOrg(o) ? (
              // listed by the reviewer but nothing installed or covered (e.g. a rename placeholder)
              <li key={o.org} className="flex min-w-0 flex-wrap items-baseline gap-x-2 text-muted">
                <span>{o.org}</span>
                <span className="text-muted">placeholder · no app</span>
              </li>
            ) : (
              <li key={o.org} className="flex min-w-0 flex-wrap items-baseline gap-x-2">
                <span className="font-medium text-fg-2">{o.org}</span>
                {o.repos_covered != null && <span className="tabular text-muted">{plural(o.repos_covered, 'repo')}</span>}
                {o.cutoff && (
                  <span className="text-subtle" title={`New work since ${formatAbsolute(o.cutoff)} is reviewed; older PRs are not.`}>
                    since {shortDate(o.cutoff)}
                  </span>
                )}
              </li>
            ),
          )}
        </ul>
      )}
      {health.error && health.failing && (
        <div className="mt-2">
          {health.at && (
            <p className="mb-0.5 text-[11px] text-muted">
              Last error <Time iso={health.at} now={now} />
            </p>
          )}
          <p className="line-clamp-2 text-[12px] break-words text-fail-ink" title={health.error}>
            {health.error}
          </p>
        </div>
      )}
      {health.error && !health.failing && (
        // a past error the poller has polled successfully since: history, not an alarm
        <p className="mt-2 line-clamp-2 text-[12px] break-words text-muted" title={health.error}>
          {health.at ? 'Recovered' : 'Last error'}: {health.error}
          {health.at && (
            <>
              {' · '}
              <Time iso={health.at} now={now} />
            </>
          )}
        </p>
      )}
    </div>
  )
}

function BudgetCell({ budget }: { budget?: PrrBudget | null }) {
  const cap = budget?.monthly_cap_usd ?? null
  const spend = budget?.spend_usd ?? null
  const g = guardInfo(budget?.guard)
  const f = cap && spend != null ? spend / cap : null
  const month = budget?.window_reset_at
    ? new Date(Date.parse(budget.window_reset_at) - 86_400_000).toLocaleDateString(undefined, { month: 'long', timeZone: 'UTC' })
    : null
  const fill = f == null ? 0 : Math.min(1, Math.max(0, f))
  const color = f != null && f >= 0.9 ? 'var(--fail)' : f != null && f >= 0.75 ? 'var(--warn)' : 'var(--bar-strong)'
  return (
    <div className="min-w-0 border-t border-border p-4 lg:border-t-0 lg:border-l lg:p-5">
      <div className="flex items-baseline justify-between gap-3">
        <Kicker>Budget{month ? ` · ${month}` : ''}</Kicker>
        {f != null && <span className="tabular text-[12px] text-muted">{capPct(f)}</span>}
      </div>
      {budget ? (
        <>
          <div className="mt-2 flex flex-wrap items-baseline gap-x-1.5">
            <span className="text-[22px] leading-7 font-semibold tracking-[-0.02em] text-fg">{usd(spend)}</span>
            {cap != null && <span className="text-[13px] text-muted">of {usd(cap)} this month</span>}
          </div>
          {cap != null && (
            <div className="relative mt-2.5">
              <div
                className="h-1.5 w-full overflow-hidden rounded-full bg-track-strong"
                role="meter"
                aria-label="Reviewer spend against its monthly cap"
                aria-valuemin={0}
                aria-valuemax={cap}
                aria-valuenow={spend ?? 0}
              >
                <div className="h-full rounded-full" style={{ width: `${fill * 100}%`, background: color }} />
              </div>
              {/* where new full reviews start to wait */}
              <span className="absolute -top-0.5 h-2.5 w-px bg-fg-2" style={{ left: '90%' }} aria-hidden />
            </div>
          )}
          <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1">
            <ToneLabel tone={g.tone} label={g.label} />
            {budget.window_reset_at && <span className="text-[12px] text-muted">resets {shortDate(budget.window_reset_at)}</span>}
          </div>
          <p className="mt-1.5 text-[11.5px] leading-4 text-subtle">
            New full reviews wait at 90% of the cap (the tick), every review at 99%.
          </p>
        </>
      ) : (
        <p className="mt-2 text-[13px] text-muted">The reviewer did not report a budget.</p>
      )}
    </div>
  )
}

function NowCell({ running, queued, now }: { running: PrrActive[]; queued: PrrActive[]; now: number }) {
  const rows = [...running.map((a) => ({ a, live: true })), ...queued.map((a) => ({ a, live: false }))]
  const shown = rows.slice(0, 6)
  return (
    <div className="min-w-0 border-t border-border p-4 lg:border-t-0 lg:border-l lg:p-5">
      <div className="flex items-baseline justify-between gap-3">
        <Kicker>Now</Kicker>
        <span className="tabular text-[12px] text-muted">
          {running.length} running · {queued.length} queued
        </span>
      </div>
      {shown.length ? (
        <ul className="mt-1.5 divide-y divide-row">
          {shown.map(({ a, live }) => {
            const t = live ? a.started_at : a.ready_at
            const at = t ? Date.parse(t) : NaN
            const right = live
              ? Number.isFinite(at)
                ? formatDuration(Math.max(0, (now - at) / 1000))
                : 'running'
              : Number.isFinite(at) && at > now
                ? `in ${formatDuration((at - now) / 1000)}`
                : 'waiting for a slot'
            return (
              <li key={`${live ? 'r' : 'q'}-${a.repo}-${a.pr}`} className="flex min-w-0 items-center gap-2.5 py-2">
                {live ? (
                  <LoaderCircle className="spin h-4 w-4 shrink-0 text-run" aria-label="Running" role="img" />
                ) : (
                  <Clock className="h-4 w-4 shrink-0 text-idle" aria-label="Queued" role="img" />
                )}
                <ExtLink href={a.pr_url} className="min-w-0 text-[13px]" title={`${a.repo}#${a.pr}`}>
                  <PrRef repo={a.repo} pr={a.pr} />
                </ExtLink>
                {a.kind && <Tag className="hidden sm:inline-flex">{kindLabel(a.kind)}</Tag>}
                <span
                  className={cn('tabular ml-auto shrink-0 text-[12px]', live ? 'text-fg-2' : 'text-muted')}
                  title={live ? 'Reviewing for' : 'Starts after the 5-minute wait'}
                >
                  {right}
                </span>
              </li>
            )
          })}
        </ul>
      ) : (
        <p className="mt-2 text-[13px] text-muted">Nothing running or queued.</p>
      )}
      {rows.length > shown.length && <p className="mt-1 text-[12px] text-subtle">+{rows.length - shown.length} more</p>}
    </div>
  )
}
