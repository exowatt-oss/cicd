/** Overview: the four numbers an executive asks about. */
import type { PrReviewerSummaryOut } from '@/api/prReviewer'
import { Kpi } from '@/components/analytics'
import { cachePct, hasRouting, ms, routerState, savingPct, usd } from '@/lib/prReviewer'

import { GraftMark } from './GraftMark'

export function OverviewKpis({ d }: { d: PrReviewerSummaryOut }) {
  const t = d.totals!
  const x = d.derived
  const cached = t.tokens_cached > 0 ? (x?.cache_hit_pct ?? cachePct(t.tokens_cached, t.tokens_in)) : null
  const saving = x?.saving_usd ?? null
  const pct = savingPct(x)
  const comments = t.inline_comments.toLocaleString('en-US')
  return (
    <section aria-label="Key figures" className="min-w-0 overflow-hidden rounded-[10px] border border-border bg-surface shadow-card">
      <div className="-mt-px -ml-px grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4">
        <Kpi
          label={`Reviews posted · ${d.days}d`}
          value={t.reviews_posted.toLocaleString('en-US')}
          hint={
            x?.comments_per_review != null
              ? `${comments} inline comments · ${x.comments_per_review.toFixed(1)} per review`
              : `${comments} inline comments`
          }
        />
        <Kpi
          label="Total spend"
          value={usd(t.cost_usd)}
          hint={[
            x?.cost_per_review != null ? `${usd(x.cost_per_review)} avg / review` : null,
            cached != null ? `${Math.round(cached)}% KV-cache hits` : null,
          ]
            .filter(Boolean)
            .join(' · ') || undefined}
        />
        <Kpi
          label={saving != null && saving < 0 ? 'More than Copilot (est.)' : 'Est. savings vs Copilot'}
          value={saving == null ? '—' : usd(Math.abs(saving))}
          tone={saving != null && saving < 0 ? 'text-warn-ink' : undefined}
          hint={
            saving == null || x?.copilot_usd_per_review == null
              ? 'no Copilot baseline reported'
              : `${pct != null ? `${Math.abs(pct)}% ${pct < 0 ? 'more' : 'cheaper'} · ` : ''}${usd(x.copilot_usd_per_review)}/review basis`
          }
        />
        <GraftKpi d={d} />
      </div>
    </section>
  )
}

/** Graft's own CPU time per review, and how long its ONNX session took to load. */
function GraftKpi({ d }: { d: PrReviewerSummaryOut }) {
  const router = routerState(d.engine)
  const r = d.routing
  const load = d.engine?.graft_load_ms
  const label = (
    <span className="inline-flex items-center gap-1.5">
      <GraftMark size={13} />
      Graft router latency
    </span>
  )
  if (router.kind === 'none') return <Kpi label={label} value="—" hint="single-model engine, no router" />
  if (router.kind === 'fallback' || router.kind === 'off')
    return <Kpi label={label} value="Sol lanes" hint={router.kind === 'off' ? 'Graft off · chunks run on Sol lanes' : 'Graft fallback · chunks run on Sol lanes'} />
  const p50 = hasRouting(r) ? r.graft_cpu_ms_p50 : null
  const loadHint = load != null ? `load ${ms(load)}` : null
  if (p50 == null)
    return <Kpi label={label} value="—" hint={['awaiting reviews', loadHint].filter(Boolean).join(' · ')} />
  return (
    <Kpi
      label={label}
      value={
        <span className="tabular">
          <span className="mr-1.5 text-[13px] font-medium text-muted">p50</span>
          {ms(p50)}
        </span>
      }
      hint={['classify on CPU', r?.graft_cpu_ms_p95 != null ? `p95 ${ms(r.graft_cpu_ms_p95)}` : null, loadHint]
        .filter(Boolean)
        .join(' · ')}
    />
  )
}
