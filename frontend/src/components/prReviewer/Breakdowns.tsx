/** Window breakdowns: per-day columns, skips, top repos, spend by model, the per-repo table. */
import { useState } from 'react'

import type { PrReviewerSummaryOut } from '@/api/prReviewer'
import { BarList, Columns } from '@/components/charts'
import { RepoGlyph } from '@/components/run'
import { Button, Empty, ExtLink, Panel, Time } from '@/components/ui'
import { cn, formatRelative } from '@/lib/format'
import { cachePct, compact, dayLabel, modelLabel, plural, repoName, skipLabel, usd } from '@/lib/prReviewer'

import { TH } from './shared'

export function ReviewsPerDay({ d, title = 'Reviews per day', height }: { d: PrReviewerSummaryOut; title?: string; height?: number }) {
  return (
    <Panel title={title} bodyClassName="px-4 pt-3 pb-4">
      <Columns
        height={height}
        caption="Reviews posted, by UTC day"
        ariaLabel={`${d.totals?.reviews_posted ?? 0} reviews posted over ${d.daily.length} days`}
        items={d.daily.map((x) => ({
          key: x.date,
          label: dayLabel(x.date),
          value: x.reviews,
          title: `${dayLabel(x.date)}: ${plural(x.reviews, 'review')} · ${x.skipped} skipped · ${usd(x.cost_usd)}`,
        }))}
      />
    </Panel>
  )
}

export function SpendPerDay({ d, title = 'Spend per day', height }: { d: PrReviewerSummaryOut; title?: string; height?: number }) {
  return (
    <Panel title={title} bodyClassName="px-4 pt-3 pb-4">
      <Columns
        height={height}
        caption="LLM spend, by UTC day (every review, failed ones included)"
        ariaLabel={`${usd(d.totals?.cost_usd ?? 0)} spent over ${d.daily.length} days`}
        tick={(v) => (v === 0 ? '0' : `$${v}`)}
        items={d.daily.map((x) => ({
          key: x.date,
          label: dayLabel(x.date),
          value: x.cost_usd,
          title: `${dayLabel(x.date)}: ${usd(x.cost_usd)} · ${plural(x.reviews, 'review')}`,
        }))}
      />
    </Panel>
  )
}

export function SkipReasons({ d }: { d: PrReviewerSummaryOut }) {
  const items = d.totals!.skipped.filter((s) => s.count > 0)
  const none = d.totals!.skipped.filter((s) => s.count === 0)
  if (!items.length) return <Empty>Nothing was skipped in this window.</Empty>
  return (
    <div className="px-4 pt-3.5 pb-4">
      <BarList
        ariaLabel="PRs skipped, by reason"
        items={items.map((s) => ({
          key: s.reason,
          label: skipLabel(s.reason),
          value: s.count,
          display: s.count.toLocaleString('en-US'),
        }))}
      />
      {none.length > 0 && (
        <p className="mt-3 text-[12px] text-subtle">None skipped as {none.map((s) => skipLabel(s.reason).toLowerCase()).join(', ')}.</p>
      )}
    </div>
  )
}

export function TopRepos({ d }: { d: PrReviewerSummaryOut }) {
  const items = d.by_repo.filter((r) => r.cost_usd > 0 || r.reviews > 0).slice(0, 8)
  if (!items.length) return <Empty>No reviews in this window.</Empty>
  return (
    <div className="px-4 pt-3.5 pb-4">
      <BarList
        ariaLabel="Top repositories by reviewer spend"
        items={items.map((r) => ({
          key: r.repo,
          label: repoName(r.repo),
          title: r.repo,
          sub: plural(r.reviews, 'review'),
          value: r.cost_usd,
          display: usd(r.cost_usd),
        }))}
      />
      {d.by_repo.length > items.length && (
        <p className="mt-3 text-[12px] text-subtle">{d.by_repo.length - items.length} more in the table below.</p>
      )}
    </div>
  )
}

export function ByModel({ d }: { d: PrReviewerSummaryOut }) {
  const items = (d.by_model ?? []).filter((m) => m.cost_usd > 0 || m.calls > 0)
  if (!items.length) return <Empty>No model calls in this window.</Empty>
  return (
    <div className="px-4 pt-3.5 pb-4">
      <BarList
        ariaLabel="Reviewer spend, by model"
        items={items.map((m) => {
          const pct = m.tokens_cached > 0 ? cachePct(m.tokens_cached, m.tokens_in) : null
          return {
            key: m.model,
            label: modelLabel(m.model),
            title: `${modelLabel(m.model)}: ${compact(m.tokens_in)} in · ${compact(m.tokens_out)} out`,
            sub: `${plural(m.calls, 'call')}${pct != null ? ` · ${Math.round(pct)}% cached` : ''}`,
            value: m.cost_usd,
            display: usd(m.cost_usd),
          }
        })}
      />
    </div>
  )
}

export function ByRepo({ d, now }: { d: PrReviewerSummaryOut; now: number }) {
  const [all, setAll] = useState(false)
  const rows = all ? d.by_repo : d.by_repo.slice(0, 12)
  return (
    <Panel title="By repository" aside={<span className="tabular">{plural(d.by_repo.length, 'repo')}</span>}>
      {!d.by_repo.length ? (
        <Empty>No reviews in this window.</Empty>
      ) : (
        <>
          <table className="w-full table-fixed text-[13px]">
            <thead>
              <tr className="border-b border-border">
                <th className={cn(TH, 'pl-4')}>Repository</th>
                <th className={cn(TH, 'w-[72px] text-right')}>Reviews</th>
                <th className={cn(TH, 'w-[80px] text-right')}>Spend</th>
                <th className={cn(TH, 'hidden w-[88px] text-right sm:table-cell')}>Per review</th>
                <th className={cn(TH, 'hidden w-[104px] pr-4 text-right md:table-cell')}>Last review</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.repo} className="border-b border-row last:border-0">
                  <td className="min-w-0 py-2 pr-3 pl-4">
                    <div className="flex min-w-0 items-center gap-2">
                      <RepoGlyph repo={r.repo} />
                      <ExtLink href={r.url} className="min-w-0 shrink" title={r.repo}>
                        <span className="truncate">{repoName(r.repo)}</span>
                      </ExtLink>
                      {/* the org gives way before the repo name does */}
                      <span className="hidden min-w-0 shrink-[8] truncate text-[12px] text-subtle sm:inline">{r.repo.split('/')[0]}</span>
                    </div>
                    <div className="truncate pl-7 text-[12px] text-subtle md:hidden">
                      {r.last_review_at ? `last review ${formatRelative(r.last_review_at, now)}` : 'no review yet'}
                    </div>
                  </td>
                  <td className="tabular py-2 pr-3 pl-3 text-right text-fg">{r.reviews.toLocaleString('en-US')}</td>
                  <td className="tabular py-2 pr-3 pl-3 text-right text-fg">{usd(r.cost_usd)}</td>
                  <td className="tabular hidden py-2 pr-3 pl-3 text-right text-fg-2 sm:table-cell">
                    {r.reviews ? usd(r.cost_usd / r.reviews) : '—'}
                  </td>
                  <td className="hidden py-2 pr-4 pl-3 text-right text-muted md:table-cell">
                    <Time iso={r.last_review_at} now={now} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {d.by_repo.length > 12 && (
            <div className="border-t border-border px-4 py-2.5">
              <Button variant="ghost" onClick={() => setAll((v) => !v)}>
                {all ? 'Show top 12' : `Show all ${d.by_repo.length}`}
              </Button>
            </div>
          )}
        </>
      )}
    </Panel>
  )
}
