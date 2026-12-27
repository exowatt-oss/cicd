/** Details tab: every review, filterable by repo and result, paged with `before` cursors. */
import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { ArrowUpRight, ChevronDown } from 'lucide-react'

import { usePrReviewerReviews, type PrReviewerSummaryOut, type PrrReview } from '@/api/prReviewer'
import { RepoGlyph } from '@/components/run'
import { StatusBadge } from '@/components/status'
import { Button, Empty, ExtLink, Panel, Segmented, Skeleton, Time, UpstreamNotice } from '@/components/ui'
import { cn, formatDuration } from '@/lib/format'
import { findingParts, kindLabel, plural, repoName, skipLabel, usd } from '@/lib/prReviewer'

import { RouteCompact } from './RoutePath'
import { PrRef, TH } from './shared'

const STATUS_OPTIONS = [
  { value: 'all', label: 'All' },
  { value: 'posted', label: 'Posted' },
  { value: 'skipped', label: 'Skipped' },
  { value: 'failed', label: 'Failed' },
]

function RepoFilter({ value, repos, onChange }: { value: string; repos: string[]; onChange: (v: string) => void }) {
  return (
    <label className="relative inline-flex max-w-full min-w-0 items-center">
      <span className="sr-only">Repository</span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="h-7 max-w-full min-w-0 appearance-none truncate rounded-md border border-border bg-surface pr-7 pl-2.5 text-[12px] font-medium text-fg-2 shadow-card transition-colors hover:border-border-strong focus-visible:outline-2"
      >
        <option value="">All repos</option>
        {repos.map((r) => (
          <option key={r} value={r}>
            {r}
          </option>
        ))}
      </select>
      <ChevronDown className="pointer-events-none absolute right-2 h-3.5 w-3.5 text-subtle" aria-hidden />
    </label>
  )
}

interface FeedCols {
  findings: boolean
  wait: boolean
  route: boolean
}

export function ReviewsFeed({ d, now }: { d: PrReviewerSummaryOut; now: number }) {
  const [sp, setSp] = useSearchParams()
  const status = STATUS_OPTIONS.some((o) => o.value === sp.get('status')) ? (sp.get('status') as string) : 'all'
  const repo = sp.get('repo') ?? ''
  // A stack of `before` cursors: [] is the newest page.
  const [cursors, setCursors] = useState<string[]>([])
  const before = cursors[cursors.length - 1] ?? null
  const q = usePrReviewerReviews({ before, repo: repo || null, status: status === 'all' ? null : status, limit: 25 })
  const repos = useMemo(() => {
    const s = new Set(d.by_repo.map((r) => r.repo))
    if (repo) s.add(repo)
    return [...s].sort((a, b) => a.localeCompare(b))
  }, [d.by_repo, repo])

  const setFilter = (k: 'status' | 'repo', v: string) => {
    const next = new URLSearchParams(sp)
    if (!v || v === 'all') next.delete(k)
    else next.set(k, v)
    setSp(next, { replace: true })
    setCursors([])
  }
  const rows = q.data?.reviews ?? []
  // Only columns the reviewer fills: an older reviewer sends no findings, queue wait or route.
  const cols: FeedCols = {
    findings: rows.some((r) => r.findings != null),
    wait: rows.some((r) => r.wait_s != null),
    route: rows.some((r) => r.route != null || r.engine != null),
  }
  return (
    <Panel
      id="reviews"
      title="Reviews"
      aside={
        <>
          <RepoFilter value={repo} repos={repos} onChange={(v) => setFilter('repo', v)} />
          <Segmented
            label="Result"
            value={status}
            options={STATUS_OPTIONS}
            onChange={(v) => setFilter('status', v)}
            className="max-w-full flex-wrap"
          />
        </>
      }
    >
      {!q.data ? (
        <div className="space-y-2 p-4">
          {Array.from({ length: 6 }, (_, i) => (
            <Skeleton key={i} className="h-11" />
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
        <Empty>
          No reviews match {repo ? repoName(repo) : 'this filter'}
          {cursors.length ? ' on this page' : ''}.
        </Empty>
      ) : (
        <div className={cn('transition-opacity', q.isPlaceholderData && 'opacity-60')}>
          <table className="w-full table-fixed text-[13px]">
            <thead>
              <tr className="border-b border-border">
                <th className={cn(TH, 'hidden w-[92px] pl-4 sm:table-cell')}>When</th>
                <th className={cn(TH, 'pl-4 sm:pl-3')}>Pull request</th>
                {/* with routes, the kind sits under the route so the PR keeps its width */}
                {cols.route ? (
                  <th className={cn(TH, 'hidden w-[150px] xl:table-cell')}>Route · kind</th>
                ) : (
                  <th className={cn(TH, 'hidden w-[104px] xl:table-cell')}>Kind</th>
                )}
                {cols.findings && <th className={cn(TH, 'hidden w-[184px] md:table-cell')}>Findings</th>}
                <th className={cn(TH, 'hidden w-[76px] text-right sm:table-cell')}>Cost</th>
                {cols.wait ? (
                  <th className={cn(TH, 'hidden w-[124px] text-right lg:table-cell')} title="Queued after the 5-minute wait · review time">
                    Wait · review
                  </th>
                ) : (
                  <th className={cn(TH, 'hidden w-[104px] text-right lg:table-cell')}>Review time</th>
                )}
                <th className={cn(TH, 'w-[112px] pr-4 sm:w-[140px]')}>Result</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <ReviewRow key={r.id} r={r} now={now} cols={cols} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {(rows.length > 0 || cursors.length > 0) && (
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-t border-border px-4 py-2.5 text-[12px] text-muted">
          <span className="tabular">
            {plural(rows.length, 'review')}
            {cursors.length ? ` · page ${cursors.length + 1}` : ' · newest first'}
            {q.data?.stale ? ' · reviewer unreachable, showing the last answer' : ''}
          </span>
          <div className="flex items-center gap-2">
            <Button onClick={() => setCursors((c) => c.slice(0, -1))} disabled={!cursors.length || q.isFetching}>
              Newer
            </Button>
            <Button
              onClick={() => q.data?.next_before && setCursors((c) => [...c, q.data!.next_before!])}
              disabled={!q.data?.next_before || q.isFetching}
            >
              Older
            </Button>
          </div>
        </div>
      )}
    </Panel>
  )
}

function Findings({ r, className }: { r: PrrReview; className?: string }) {
  const parts = findingParts(r.findings)
  if (r.status !== 'posted' || !r.findings) return <span className={cn('text-subtle', className)}>—</span>
  if (!parts.length) return <span className={cn('text-subtle', className)}>No findings</span>
  return (
    <span className={cn('flex min-w-0 flex-wrap gap-x-2.5 gap-y-0.5', className)}>
      {parts.map((p) => (
        <span key={p.key} className={cn('whitespace-nowrap', p.tone === 'fail' ? 'text-fail-ink' : p.tone === 'warn' ? 'text-warn-ink' : 'text-muted')}>
          <span className="tabular font-medium">{p.n}</span> {p.label}
        </span>
      ))}
    </span>
  )
}

function reviewTime(r: PrrReview): string | null {
  return r.finished_at ?? r.started_at ?? r.ready_at ?? null
}

function ReviewRow({ r, now, cols }: { r: PrrReview; now: number; cols: FeedCols }) {
  const at = reviewTime(r)
  const billed = r.cost_usd != null && r.cost_usd > 0
  const routed = cols.route && r.status !== 'skipped'
  return (
    <tr className="border-b border-row align-top last:border-0">
      <td className="hidden py-2.5 pr-3 pl-4 text-muted sm:table-cell">
        <Time iso={at} now={now} />
      </td>
      <td className="min-w-0 py-2.5 pr-3 pl-4 sm:pl-3">
        <div className="flex min-w-0 items-center gap-2">
          <RepoGlyph repo={r.repo} className="hidden sm:inline-flex" />
          <ExtLink href={r.pr_url} className="min-w-0 font-medium" title={`${r.repo}#${r.pr}`}>
            <PrRef repo={r.repo} pr={r.pr} />
          </ExtLink>
        </div>
        <div className="mt-0.5 truncate text-[12.5px] text-fg-2" title={r.pr_title ?? undefined}>
          {r.pr_title ?? <span className="text-subtle">untitled</span>}
          {r.author && <span className="text-subtle"> · {r.author}</span>}
        </div>
        <div className="mt-0.5 flex min-w-0 flex-wrap items-center gap-x-1.5 text-[12px] text-subtle xl:hidden">
          <span>{kindLabel(r.kind)}</span>
          {routed && (
            <span className="inline-flex min-w-0 items-center gap-x-1.5">
              <span aria-hidden>·</span>
              <RouteCompact r={r} />
            </span>
          )}
          <span className="sm:hidden">
            · <Time iso={at} now={now} />
          </span>
          {billed && <span className="sm:hidden">· {usd(r.cost_usd)}</span>}
          {r.latency_s != null && r.status !== 'skipped' && <span className="hidden sm:inline lg:hidden">· {formatDuration(r.latency_s)}</span>}
        </div>
        {r.status === 'posted' && r.findings && <Findings r={r} className="mt-1 text-[12px] md:hidden" />}
      </td>
      {cols.route ? (
        <td className="hidden min-w-0 py-2.5 pr-3 pl-3 text-[12.5px] xl:table-cell">
          {routed ? <RouteCompact r={r} className="max-w-full" /> : <span className="text-subtle">—</span>}
          <div className="mt-0.5 text-[12px] text-subtle">{kindLabel(r.kind)}</div>
        </td>
      ) : (
        <td className="hidden py-2.5 pr-3 pl-3 text-fg-2 xl:table-cell">{kindLabel(r.kind)}</td>
      )}
      {cols.findings && (
        <td className="hidden py-2.5 pr-3 pl-3 text-[12.5px] md:table-cell">
          <Findings r={r} />
        </td>
      )}
      <td className="tabular hidden py-2.5 pr-3 pl-3 text-right text-fg-2 sm:table-cell">
        {billed ? usd(r.cost_usd) : <span className="text-subtle">—</span>}
      </td>
      <td className="tabular hidden py-2.5 pr-3 pl-3 text-right text-[12.5px] text-muted lg:table-cell">
        {r.status === 'skipped' || (r.wait_s == null && r.latency_s == null) ? (
          <span className="text-subtle">—</span>
        ) : cols.wait ? (
          <>
            {formatDuration(r.wait_s)} · <span className="text-fg-2">{formatDuration(r.latency_s)}</span>
          </>
        ) : (
          <span className="text-fg-2">{formatDuration(r.latency_s)}</span>
        )}
      </td>
      <td className="py-2.5 pr-4 pl-3">
        {r.review_url ? (
          <a
            href={r.review_url}
            target="_blank"
            rel="noreferrer"
            className="group/rv inline-flex items-center gap-0.5 underline-offset-2 hover:underline"
            title="Open the review on GitHub"
          >
            <StatusBadge status={r.status} subtle />
            <ArrowUpRight className="h-3 w-3 shrink-0 text-subtle transition-colors group-hover/rv:text-fg" aria-hidden />
          </a>
        ) : (
          <StatusBadge status={r.status} subtle />
        )}
        {r.status === 'skipped' && <div className="mt-0.5 text-[12px] text-muted">{skipLabel(r.skip_reason)}</div>}
      </td>
    </tr>
  )
}
