/** Overview: the latest reviews as journeys (PR → Graft → lane → models → outcome), not a table. */
import { ArrowRight } from 'lucide-react'

import { usePrReviewerReviews, type PrrReview } from '@/api/prReviewer'
import { RepoGlyph } from '@/components/run'
import { StatusBadge } from '@/components/status'
import { Empty, ExtLink, Panel, Skeleton, Time, UpstreamNotice } from '@/components/ui'
import { cn } from '@/lib/format'
import { cachePct, findingParts, latency, usdFine, type FindingPart } from '@/lib/prReviewer'

import { RoutePath } from './RoutePath'
import { PrRef } from './shared'

const SHOWN = 15

const DOT: Record<FindingPart['key'], string> = {
  critical: 'bg-fail',
  major: 'bg-warn',
  minor: 'bg-bar',
  suggestions: 'bg-track-strong',
}

function Legend() {
  return (
    <span className="flex flex-wrap items-center gap-x-3" aria-hidden>
      {(['critical', 'major', 'minor', 'suggestions'] as const).map((k) => (
        <span key={k} className="inline-flex items-center gap-1">
          <span className={cn('h-1.5 w-1.5 rounded-full', DOT[k])} />
          {k === 'suggestions' ? 'suggestion' : k}
        </span>
      ))}
    </span>
  )
}

export function RecentJourneys({ now, onViewAll }: { now: number; onViewAll: () => void }) {
  const q = usePrReviewerReviews({ before: null, repo: null, status: null, limit: 40 })
  // Skipped PRs never reached the engine: a journey starts with a review.
  const rows = (q.data?.reviews ?? []).filter((r) => r.status !== 'skipped').slice(0, SHOWN)
  return (
    <Panel title="Recent PR journeys" aside={<Legend />}>
      {!q.data ? (
        <div className="space-y-2 p-4">
          {Array.from({ length: 5 }, (_, i) => (
            <Skeleton key={i} className="h-12" />
          ))}
        </div>
      ) : q.data.problem && !rows.length ? (
        <UpstreamNotice
          upstream={q.data.upstream}
          problem={q.data.problem}
          onRetry={() => void q.refetch()}
          compact
          title={q.data.upstream.state === 'unconfigured' ? undefined : 'Reviewer API unavailable'}
        />
      ) : !rows.length ? (
        <Empty>No reviews yet.</Empty>
      ) : (
        <ul className={cn('divide-y divide-row transition-opacity', q.isPlaceholderData && 'opacity-60')} aria-label="Recent PR journeys">
          {rows.map((r) => (
            <JourneyRow key={r.id} r={r} now={now} />
          ))}
        </ul>
      )}
      <div className="border-t border-border px-4 py-2.5 lg:px-5">
        <button
          type="button"
          onClick={onViewAll}
          className="inline-flex items-center gap-1 text-[12px] font-medium text-muted transition-colors hover:text-fg"
        >
          View all in Details
          <ArrowRight className="h-3 w-3" aria-hidden />
        </button>
      </div>
    </Panel>
  )
}

function JourneyRow({ r, now }: { r: PrrReview; now: number }) {
  const at = r.finished_at ?? r.started_at ?? r.ready_at ?? null
  return (
    <li className="grid min-w-0 gap-x-6 gap-y-1.5 px-4 py-3 lg:grid-cols-[minmax(0,0.85fr)_minmax(0,1.3fr)_auto] lg:items-center lg:px-5">
      <div className="min-w-0">
        <div className="flex min-w-0 items-center gap-2">
          <RepoGlyph repo={r.repo} />
          <ExtLink href={r.pr_url} className="min-w-0 text-[13px] font-medium" title={`${r.repo}#${r.pr}`}>
            <PrRef repo={r.repo} pr={r.pr} />
          </ExtLink>
          <span className="shrink-0 text-[12px] text-subtle">
            <Time iso={at} now={now} />
          </span>
        </div>
        <div className="mt-0.5 min-w-0 truncate pl-7 text-[12.5px] text-fg-2" title={r.pr_title ?? undefined}>
          {r.review_url ? (
            <a href={r.review_url} target="_blank" rel="noreferrer" className="underline-offset-2 hover:text-fg hover:underline" title="Open the review on GitHub">
              {r.pr_title || 'Open the review'}
            </a>
          ) : (
            (r.pr_title ?? <span className="text-subtle">untitled</span>)
          )}
        </div>
      </div>
      <RoutePath r={r} className="pl-7 lg:pl-0" />
      <Outcome r={r} />
    </li>
  )
}

function Outcome({ r }: { r: PrrReview }) {
  const cache = cachePct(r.tokens_cached, r.tokens_in)
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 pl-7 text-[12px] lg:flex-nowrap lg:justify-end lg:pl-0">
      <div className="lg:w-[104px]">
        <FindingDots r={r} />
      </div>
      <span className="tabular whitespace-nowrap text-fg-2 lg:w-[52px] lg:text-right" title="Review time">
        {r.latency_s != null ? latency(r.latency_s) : '—'}
      </span>
      <span className="tabular whitespace-nowrap text-muted lg:w-[86px] lg:text-right" title="Input tokens served from the KV cache">
        {cache != null ? `${Math.round(cache)}% cached` : '—'}
      </span>
      <span className="tabular whitespace-nowrap font-medium text-fg lg:w-[54px] lg:text-right" title="What the gateway billed">
        {r.cost_usd != null && r.cost_usd > 0 ? usdFine(r.cost_usd) : '—'}
      </span>
    </div>
  )
}

function FindingDots({ r }: { r: PrrReview }) {
  if (r.status === 'failed') return <StatusBadge status="failed" subtle />
  if (r.status !== 'posted' || !r.findings) return <span className="text-subtle">—</span>
  const parts = findingParts(r.findings)
  if (!parts.length) return <span className="text-subtle">no findings</span>
  return (
    <span className="inline-flex flex-wrap items-center gap-x-2.5" role="img" aria-label={parts.map((p) => `${p.n} ${p.label}`).join(', ')}>
      {parts.map((p) => (
        <span key={p.key} className="inline-flex items-center gap-1" title={`${p.n} ${p.label}`}>
          <span className={cn('h-1.5 w-1.5 shrink-0 rounded-full', DOT[p.key])} aria-hidden />
          <span className="tabular text-fg-2">{p.n}</span>
        </span>
      ))}
    </span>
  )
}
