/** One review's route through Wingman v2, from real route telemetry only. */
import { ArrowRight } from 'lucide-react'

import type { PrrReview } from '@/api/prReviewer'
import { cn } from '@/lib/format'
import { modelLabel, modelShort, ms, plural, routeView } from '@/lib/prReviewer'

import { GraftMark } from './GraftMark'
import { ModelChip } from './shared'

function Arrow() {
  return <ArrowRight className="h-3 w-3 shrink-0 text-subtle" aria-hidden />
}

function Models({ models }: { models: string[] }) {
  if (!models.length) return null
  return (
    <span className="inline-flex flex-wrap items-center gap-1">
      {models.map((m) => (
        <ModelChip key={m} title={modelLabel(m)}>
          {modelShort(m)}
        </ModelChip>
      ))}
    </span>
  )
}

/**
 * `[Graft 24 ms · p=0.81] → T2 · Parallel Squad → Sol Luna`. A fallback reads "Sol lanes"; a
 * review from before route telemetry only names its engine; nothing at all renders nothing.
 */
export function RoutePath({ r, className }: { r: Pick<PrrReview, 'route' | 'engine'>; className?: string }) {
  const v = routeView(r)
  if (v.kind === 'none') return null
  const base = cn('flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1 text-[12px]', className)
  if (v.kind === 'engine') {
    return (
      <div className={base}>
        <span className="inline-flex h-[18px] items-center rounded-[4px] bg-selected px-1.5 text-[11px] font-medium text-muted" title={v.title}>
          {v.label}
        </span>
      </div>
    )
  }
  if (v.kind === 'fallback') {
    return (
      <div className={base} aria-label={`Graft fallback: Sol lanes (${v.reason})`}>
        <span className="inline-flex items-center gap-1.5 text-fg-2">
          <GraftMark size={13} className="text-muted" />
          <span className="font-medium">Sol lanes</span>
        </span>
        <span className="text-subtle">{v.reason}</span>
        {v.models.length > 0 && (
          <>
            <Arrow />
            <Models models={v.models} />
          </>
        )}
      </div>
    )
  }
  const stats = [v.cpuMs != null ? ms(v.cpuMs) : null, v.p != null ? `p=${v.p.toFixed(2)}` : null].filter(Boolean)
  return (
    <div
      className={base}
      aria-label={`Graft ${stats.join(', ')} to ${v.lane.tier} ${v.lane.name}${v.models.length ? `, ${v.models.map(modelShort).join(' and ')}` : ''}`}
    >
      <span
        className="inline-flex items-center gap-1.5"
        title={`Graft scored ${v.hunks != null ? plural(v.hunks, 'hunk') : 'the diff'} on the CPU`}
      >
        <GraftMark size={13} />
        {stats.length > 0 && <span className="tabular text-muted">{stats.join(' · ')}</span>}
      </span>
      <Arrow />
      <span className="whitespace-nowrap">
        <span className="mono text-[11px] text-muted">{v.lane.tier}</span>
        <span className="text-subtle"> · </span>
        <span className="font-medium text-fg-2">{v.lane.name}</span>
      </span>
      {v.models.length > 0 && (
        <>
          <Arrow />
          <Models models={v.models} />
          {v.workers != null && v.workers > 1 && <span className="tabular text-subtle">{v.workers} workers</span>}
        </>
      )}
    </div>
  )
}

/** The route in one short line for the reviews table: "T2 · Squad 24 ms", "Sol lanes", "Wingman v2". */
export function RouteCompact({ r, className }: { r: Pick<PrrReview, 'route' | 'engine'>; className?: string }) {
  const v = routeView(r)
  if (v.kind === 'none') return <span className={cn('text-subtle', className)}>—</span>
  if (v.kind === 'engine')
    return (
      <span className={cn('text-muted', className)} title={v.title}>
        {v.label}
      </span>
    )
  if (v.kind === 'fallback')
    return (
      <span className={cn('inline-flex items-center gap-1.5 whitespace-nowrap text-fg-2', className)} title={`Graft fallback: ${v.reason}`}>
        <GraftMark size={12} className="text-muted" />
        Sol lanes
      </span>
    )
  return (
    <span
      className={cn('inline-flex min-w-0 items-center gap-1.5 whitespace-nowrap', className)}
      title={`${v.lane.tier} ${v.lane.name}${v.p != null ? ` · p=${v.p.toFixed(2)}` : ''}${v.cpuMs != null ? ` · ${ms(v.cpuMs)} on CPU` : ''}`}
    >
      <GraftMark size={12} />
      <span className="text-fg-2">
        <span className="mono text-[11px] text-muted">{v.lane.tier}</span> {v.lane.short}
      </span>
      {v.cpuMs != null && <span className="tabular text-subtle">{ms(v.cpuMs)}</span>}
    </span>
  )
}
