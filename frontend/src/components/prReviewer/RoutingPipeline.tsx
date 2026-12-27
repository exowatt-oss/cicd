/**
 * Overview hero: Incoming PRs → Graft v2 L14 on the CPU → three lanes, drawn from the reviewer's
 * routing roll-up. Static by design: the only motion is the live dot while a review is really
 * running. Without route telemetry it shows the architecture and says when the numbers arrive.
 */
import { ArrowDown, ArrowRight } from 'lucide-react'

import type { PrReviewerSummaryOut, PrrTier } from '@/api/prReviewer'
import { Kicker } from '@/components/run'
import { Panel } from '@/components/ui'
import { cn } from '@/lib/format'
import {
  EMPTY_ROUTING_CAPTION,
  hasRouting,
  laneSplit,
  modelLabel,
  ms,
  plural,
  routerName,
  routerState,
  usd,
  type RouterKind,
} from '@/lib/prReviewer'

import { GraftMark } from './GraftMark'

const LANE_COLOR: Record<PrrTier, string> = { T0: 'var(--lane-t0)', T1: 'var(--lane-t1)', T2: 'var(--lane-t2)' }
/** Lane centres in the fan-out's 0..600 viewBox: the lanes are three equal grid rows. */
const LANE_Y: Record<PrrTier, number> = { T0: 100, T1: 300, T2: 500 }

export function RouterStatus({ kind, label }: { kind: RouterKind; label: string }) {
  if (kind === 'none') return null
  return (
    <span className="inline-flex items-center gap-1.5 text-[12px]">
      <GraftMark size={14} />
      {kind === 'active' && <span className="h-1.5 w-1.5 rounded-full bg-ok" aria-hidden />}
      <span className={cn('font-medium', kind === 'active' ? 'text-ok-ink' : 'text-muted')}>{label}</span>
    </span>
  )
}

export function RoutingPipeline({ d }: { d: PrReviewerSummaryOut }) {
  const router = routerState(d.engine)
  const r = d.routing
  const live = hasRouting(r)
  const split = laneSplit(live ? r : null)
  const running = d.poller?.running.length ?? 0
  const incoming = live ? r.classified_reviews : (d.totals?.reviews_posted ?? 0)
  const fallback = router.kind === 'fallback' || router.kind === 'off'
  return (
    <Panel title="Graft routing" aside={<RouterStatus kind={router.kind} label={router.label} />}>
      {/* one row on wide screens; router on top of the lanes on mid widths; a column on phones */}
      <div className="grid min-w-0 grid-cols-1 p-4 md:grid-cols-[minmax(0,1fr)_2.25rem_minmax(0,1.4fr)] lg:p-5 xl:grid-cols-[minmax(0,10.5rem)_2.25rem_minmax(0,14rem)_4.5rem_minmax(0,1fr)]">
        {/* incoming */}
        <div className="flex min-w-0 items-center">
          <div className="w-full rounded-[10px] border border-border bg-surface-2 px-4 py-3.5">
            <Kicker>Incoming PRs</Kicker>
            <div className="tabular mt-1.5 text-[28px] leading-8 font-semibold tracking-[-0.02em] text-fg">
              {incoming.toLocaleString('en-US')}
            </div>
            <div className="mt-0.5 text-[12px] text-muted">
              {live ? 'reviews routed' : 'reviews posted'} · {d.days}d
            </div>
            {running > 0 && (
              // real work in flight: the one thing on this diagram that moves
              <div className="mt-2 flex items-center gap-1.5 text-[12px] text-run-ink">
                <span className="breathe h-1.5 w-1.5 shrink-0 rounded-full bg-run" aria-hidden />
                {running} reviewing now
              </div>
            )}
          </div>
        </div>
        <Connector />
        {/* the router */}
        <div className="flex min-w-0 items-center">
          <div className="w-full rounded-[10px] border border-border bg-surface-2 px-4 py-3.5">
            <div className="flex min-w-0 items-center gap-2.5">
              <GraftMark size={26} />
              <div className="min-w-0">
                <div className="truncate text-[14px] leading-5 font-semibold text-fg">{routerName(d.engine)}</div>
                <div className="text-[11.5px] text-muted">CPU router · ONNX</div>
              </div>
            </div>
            <dl className="mt-3 grid grid-cols-[minmax(0,1fr)_auto] gap-x-3 gap-y-1 text-[12px]">
              <Metric label="classify p50" value={live && r.graft_cpu_ms_p50 != null ? ms(r.graft_cpu_ms_p50) : '—'} />
              <Metric label="classify p95" value={live && r.graft_cpu_ms_p95 != null ? ms(r.graft_cpu_ms_p95) : '—'} />
              <Metric label="session load" value={d.engine?.graft_load_ms != null ? ms(d.engine.graft_load_ms) : '—'} />
              <Metric label="hunks scored" value={live ? r.total_hunks.toLocaleString('en-US') : '—'} />
            </dl>
            {fallback && <p className="mt-2.5 text-[12px] leading-4 text-muted">Fallback: every chunk runs on the safe Sol lanes.</p>}
          </div>
        </div>
        <FanOut split={split} />
        {/* the lanes: three equal rows, so the fan-out lands on their centres */}
        <ul
          className="grid min-w-0 grid-cols-1 divide-y divide-border rounded-[10px] border border-border md:col-span-3 md:grid-cols-3 md:divide-x md:divide-y-0 xl:col-span-1 xl:grid-cols-1 xl:grid-rows-3 xl:divide-x-0 xl:divide-y"
          aria-label="Review lanes"
        >
          {split.map(({ lane, n, pct }) => (
            <li key={lane.tier} className="flex min-w-0 flex-col justify-center gap-1 px-4 py-2.5">
              <div className="flex min-w-0 items-baseline gap-2">
                <span className="mono shrink-0 text-[11px] text-muted">{lane.tier}</span>
                <span className="min-w-0 truncate text-[13px] font-semibold text-fg">{lane.name}</span>
                <span className="tabular ml-auto shrink-0 text-[14px] font-semibold text-fg">{live ? n.toLocaleString('en-US') : '—'}</span>
                <span className="tabular w-9 shrink-0 text-right text-[12px] text-muted">{pct != null ? `${pct}%` : ''}</span>
              </div>
              <div className="line-clamp-2 min-w-0 text-[12px] text-muted" title={`${lane.models} · ${lane.risk}`}>
                {lane.models} <span className="text-subtle">· {lane.risk.toLowerCase()}</span>
              </div>
              <div className="mt-0.5 h-1.5 w-full overflow-hidden rounded-full bg-track" aria-hidden>
                {pct != null && pct > 0 && (
                  <div className="h-full rounded-full" style={{ width: `${Math.max(pct, 1.5)}%`, background: LANE_COLOR[lane.tier] }} />
                )}
              </div>
            </li>
          ))}
        </ul>
      </div>
      <div className="flex min-w-0 flex-col gap-3 border-t border-border px-4 py-3 lg:px-5 xl:flex-row xl:items-center xl:justify-between xl:gap-6">
        <p className="min-w-0 text-[12px] leading-4 text-muted">
          {live ? (
            <>
              {plural(r.graft_classified, 'review')} scored by Graft
              {r.fallback_reviews > 0 && <> · {plural(r.fallback_reviews, 'fallback')} to the Sol lanes</>}
            </>
          ) : (
            EMPTY_ROUTING_CAPTION
          )}
        </p>
        <ModelSplit d={d} />
      </div>
    </Panel>
  )
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <>
      <dt className="min-w-0 truncate text-muted">{label}</dt>
      <dd className="tabular text-right font-medium text-fg">{value}</dd>
    </>
  )
}

/** Incoming → Graft: a hairline with an arrow (down when the diagram stacks). */
function Connector() {
  return (
    <div className="flex min-w-0 items-center justify-center py-1.5 md:py-0" aria-hidden>
      <ArrowDown className="h-4 w-4 text-subtle md:hidden" />
      <div className="hidden w-full items-center md:flex">
        <div className="h-px flex-1 bg-border-strong" />
        <ArrowRight className="-ml-1.5 h-3.5 w-3.5 shrink-0 text-subtle" />
      </div>
    </div>
  )
}

/** Graft → lanes: one curve per lane, its weight the lane's share of reviews. */
function FanOut({ split }: { split: ReturnType<typeof laneSplit> }) {
  return (
    // relative + absolute svg: the curves fill the row without giving it a height of their own
    <div className="relative flex min-w-0 items-center justify-center py-1.5 md:col-span-3 xl:col-span-1 xl:py-0" aria-hidden>
      <ArrowDown className="h-4 w-4 text-subtle xl:hidden" />
      <svg viewBox="0 0 100 600" preserveAspectRatio="none" className="absolute inset-0 hidden h-full w-full xl:block">
        {split.map(({ lane, pct }) => {
          const y = LANE_Y[lane.tier]
          const on = pct != null && pct > 0
          return (
            <path
              key={lane.tier}
              d={`M0 300 C 55 300, 45 ${y}, 100 ${y}`}
              fill="none"
              stroke={on ? LANE_COLOR[lane.tier] : 'var(--border-strong)'}
              strokeWidth={on ? 1.25 + (pct / 100) * 4 : 1}
              strokeLinecap="round"
              vectorEffect="non-scaling-stroke"
            />
          )
        })}
      </svg>
    </div>
  )
}

/** Where the money went, by model: always real, so the hero is never empty. */
function ModelSplit({ d }: { d: PrReviewerSummaryOut }) {
  const items = (d.by_model ?? []).filter((m) => m.cost_usd > 0)
  const total = items.reduce((a, m) => a + m.cost_usd, 0)
  if (!items.length || total <= 0) return null
  return (
    <div className="min-w-0 xl:w-[min(30rem,55%)]">
      <div className="mb-1.5 text-[11.5px] text-subtle">Spend by model · {d.days}d</div>
      <ul className="grid min-w-0 grid-cols-1 gap-x-5 gap-y-2 sm:grid-cols-3" aria-label="Spend by model">
        {items.slice(0, 3).map((m) => {
          const f = m.cost_usd / total
          return (
            <li key={m.model} className="min-w-0">
              <div className="flex min-w-0 items-baseline gap-2 text-[12px]">
                <span className="min-w-0 truncate text-fg-2">{modelLabel(m.model)}</span>
                <span className="tabular ml-auto shrink-0 font-medium text-fg">{usd(m.cost_usd)}</span>
              </div>
              <div className="mt-1 h-1 w-full overflow-hidden rounded-full bg-track">
                <div className="h-full rounded-full bg-bar" style={{ width: `${Math.max(f * 100, 1)}%` }} />
              </div>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
