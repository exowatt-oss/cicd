import { ExternalLink } from 'lucide-react'

import { cn, formatPercent } from '@/lib/format'
import { secs, type Bar, type Basis, type PartTone, type SavingsView } from '@/lib/mbsStory'

const TONE: Record<PartTone, string> = {
  rr: 'story-part-rr',
  compile: 'story-part-rr',
  mbs: 'story-part-mbs',
  pull: 'story-part-pull',
}

export function BasisTag({ basis, className }: { basis: Basis; className?: string }) {
  return (
    <span
      className={cn('story-basis', className)}
      data-basis={basis}
      title={basis === 'measured' ? "This run's own recorded seconds" : 'A median of other recorded runs, not this run'}
    >
      {basis === 'measured' ? 'Measured' : 'Estimated'}
    </span>
  )
}

function BarLine({ who, bar, max, strong }: { who: string; bar: Bar | null; max: number; strong?: boolean }) {
  return (
    <div className={cn('story-barline', strong && 'story-barline-strong')}>
      <span className="story-who">{who}</span>
      <span className="story-track" aria-hidden>
        {bar?.parts.map((p, i) => (
          <span key={i} className={cn('story-part', TONE[p.tone])} style={{ width: `${max ? (p.secs / max) * 100 : 0}%` }} title={`${p.label}: ${secs(p.secs)}`} />
        ))}
      </span>
      <span className="story-val tabular">{bar ? secs(bar.secs) : '—'}</span>
      <span className="story-meta">
        <span className="story-val-basis">{bar && <BasisTag basis={bar.basis} />}</span>
        {bar && (
          <span className="story-src">
            {bar.href ? (
              <a href={bar.href} target="_blank" rel="noreferrer" className="hover:text-fg hover:underline">
                {bar.source}
                <ExternalLink className="ml-1 inline h-3 w-3 align-[-2px]" aria-hidden />
              </a>
            ) : (
              bar.source
            )}
          </span>
        )}
      </span>
    </div>
  )
}

/** Two bars per stage (without MBS vs with MBS) and the total, on one shared scale. */
export function SavingsBars({ view, compact = false, className }: { view: SavingsView; compact?: boolean; className?: string }) {
  const all = view.rows.flatMap((r) => [r.without?.secs ?? 0, r.with?.secs ?? 0])
  if (view.total) all.push(view.total.without, view.total.with)
  const max = Math.max(1, ...all)
  const legend = new Set(view.rows.flatMap((r) => [...(r.without?.parts ?? []), ...(r.with?.parts ?? [])].map((p) => p.tone)))
  return (
    <div className={cn('story-savings', compact && 'story-savings-compact', className)}>
      <ul className="story-legend" aria-label="Legend">
        {(legend.has('rr') || legend.has('compile')) && (
          <li>
            <span className="story-key story-part-rr" aria-hidden />
            Roadrunner / compile
          </li>
        )}
        {legend.has('mbs') && (
          <li>
            <span className="story-key story-part-mbs" aria-hidden />
            MBS verify
          </li>
        )}
        {legend.has('pull') && (
          <li>
            <span className="story-key story-part-pull" aria-hidden />
            Pull the verified binary
          </li>
        )}
      </ul>
      {view.rows.map((r) => (
        <section key={r.id} className="story-stagebars" aria-label={r.label}>
          <h4 className="story-stage-name">{r.label}</h4>
          <BarLine who="Without MBS" bar={r.without} max={max} />
          <BarLine who="With MBS" bar={r.with} max={max} />
        </section>
      ))}
      {view.total && (
        <section className="story-stagebars story-total" aria-label="Total">
          <h4 className="story-stage-name">
            Both stages
            <span className={cn('story-saved tabular', view.total.saved < 0 && 'story-saved-neg')}>
              {view.total.saved >= 0 ? `${secs(view.total.saved)} saved` : `${secs(-view.total.saved)} more`}
              <span className="text-subtle"> · {formatPercent(Math.abs(view.total.pct))}</span>
            </span>
          </h4>
          <BarLine
            who="Without MBS"
            strong
            max={max}
            bar={{
              secs: view.total.without,
              basis: view.total.withoutBasis,
              parts: [{ label: 'Without MBS', secs: view.total.without, tone: 'rr' }],
              source: 'Sum of the stages above',
            }}
          />
          <BarLine
            who="With MBS"
            strong
            max={max}
            bar={{
              secs: view.total.with,
              basis: view.total.withBasis,
              parts: view.rows.flatMap((r) => r.with?.parts ?? []),
              source: 'Sum of the stages above',
            }}
          />
        </section>
      )}
      {view.notes.length > 0 && (
        <ul className="story-notes">
          {view.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      )}
    </div>
  )
}
