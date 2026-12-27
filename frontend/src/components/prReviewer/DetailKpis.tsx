/** Details tab: the full eight-tile KPI grid for the window. */
import type { PrReviewerSummaryOut } from '@/api/prReviewer'
import { Kpi } from '@/components/analytics'
import { formatDuration } from '@/lib/format'
import { cachePct, compact, skipLabel, usd } from '@/lib/prReviewer'

function formatDays(n: number): string {
  if (n >= 10) return `${Math.round(n)} days`
  const r = Math.round(n * 10) / 10
  return `${r} day${r === 1 ? '' : 's'}`
}

export function DetailKpis({ d }: { d: PrReviewerSummaryOut }) {
  const t = d.totals!
  const x = d.derived
  const saving = x?.saving_usd ?? null
  const topSkips = t.skipped.filter((s) => s.count > 0).slice(0, 2)
  const cached = t.tokens_cached > 0 ? (x?.cache_hit_pct ?? cachePct(t.tokens_cached, t.tokens_in)) : null
  return (
    <div className="min-w-0 overflow-hidden rounded-[10px] border border-border bg-surface shadow-card">
      <div className="-mt-px -ml-px grid grid-cols-2 md:grid-cols-4">
        <Kpi
          label={`Reviews posted · ${d.days}d`}
          value={t.reviews_posted.toLocaleString('en-US')}
          hint={`${t.billed_reviews.toLocaleString('en-US')} billed runs`}
        />
        <Kpi
          label="Spent"
          value={usd(t.cost_usd)}
          hint={
            cached != null
              ? `${compact(t.tokens_in)} in (${Math.round(cached)}% cached) · ${compact(t.tokens_out)} out`
              : `${compact(t.tokens_in)} tokens in · ${compact(t.tokens_out)} out`
          }
        />
        <Kpi
          label="Per review"
          value={usd(x?.cost_per_review)}
          hint={
            x?.cost_per_review_p50 != null
              ? `mean · p50 ${usd(x.cost_per_review_p50)}${x.p50_complete ? '' : ` (latest ${x.p50_sample})`}`
              : 'mean'
          }
        />
        <Kpi
          label="Projected / month"
          value={usd(x?.projected_monthly_usd)}
          hint={
            x?.run_rate_days != null
              ? `${x.run_rate_days < 7 ? 'early estimate · ' : ''}run rate over ${formatDays(x.run_rate_days)}`
              : undefined
          }
        />
        <Kpi
          label={saving != null && saving < 0 ? 'More than Copilot' : 'Saved vs Copilot'}
          value={saving == null ? '—' : usd(Math.abs(saving))}
          tone={saving != null && saving < 0 ? 'text-warn-ink' : undefined}
          hint={
            x?.copilot_estimate_usd != null
              ? `Copilot est. ${usd(x.copilot_estimate_usd)} at ${usd(x.copilot_usd_per_review)}/review`
              : 'no Copilot baseline reported'
          }
        />
        <Kpi
          label="Inline comments"
          value={t.inline_comments.toLocaleString('en-US')}
          hint={x?.comments_per_review != null ? `${x.comments_per_review.toFixed(1)} per review` : undefined}
        />
        <Kpi
          label="PRs skipped"
          value={t.skipped_total.toLocaleString('en-US')}
          hint={topSkips.length ? topSkips.map((s) => `${s.count} ${skipLabel(s.reason).toLowerCase()}`).join(' · ') : 'none'}
        />
        <Kpi
          label="Review time p50"
          value={x?.latency_p50_s != null ? formatDuration(x.latency_p50_s) : '—'}
          hint={x?.wait_p50_s != null ? `after ${formatDuration(x.wait_p50_s)} queued` : undefined}
        />
      </div>
    </div>
  )
}
