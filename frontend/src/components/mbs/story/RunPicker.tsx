import { useMbsSubmissions, type MbsSubmissionSummary } from '@/api/mbs'
import { cn } from '@/lib/format'
import { refLabel, repoShortName, stateInfo } from '@/lib/mbs'
import { FEATURED, type FeaturedRun } from '@/lib/mbsStory'

function runLabel(s: MbsSubmissionSummary, chips: FeaturedRun[]): string {
  const f = chips.find((x) => x.id === s.id)
  if (f) return `${f.label} · ${f.note}`
  return `${repoShortName(s.repo)} ${refLabel(s)} · ${stateInfo(s.state).label} · ${s.id.slice(0, 8)}`
}

/** The pilot runs (and `extra`, the newest run with test boxes) as buttons, plus every other recent submission in a menu. */
export function RunPicker({ value, onChange, extra }: { value: string; onChange: (id: string) => void; extra?: FeaturedRun | null }) {
  const list = useMbsSubmissions({ limit: 50 })
  const chips = extra && !FEATURED.some((f) => f.id === extra.id) ? [...FEATURED.slice(0, 4), extra, ...FEATURED.slice(4)] : FEATURED
  const others = (list.data ?? []).filter((s) => !chips.some((f) => f.id === s.id) && ['accepted', 'rejected'].includes(s.state))
  const isFeatured = chips.some((f) => f.id === value)
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2" role="group" aria-label="Pick a real run">
      {chips.map((f) => {
        const on = f.id === value
        const bad = f.note.startsWith('Rejected')
        return (
          <button
            key={f.id}
            type="button"
            aria-pressed={on}
            onClick={() => onChange(f.id)}
            className={cn(
              'inline-flex h-8 items-center gap-2 rounded-full border px-3 text-[12.5px] transition-colors',
              on ? 'border-brand bg-brand-soft font-medium text-fg' : 'border-border-strong bg-surface text-fg-2 hover:bg-hover',
            )}
          >
            <span className={cn('h-2 w-2 rounded-full', bad ? 'bg-fail' : 'bg-ok')} aria-hidden />
            {f.label}
            <span className="text-muted">{f.note.replace('Accepted, ', '')}</span>
          </button>
        )
      })}
      {others.length > 0 && (
        <label className="inline-flex min-w-0 items-center gap-2 text-[12.5px] text-muted">
          <span className="sr-only">Other runs</span>
          <select
            className={cn('mbs-select h-8 max-w-[18rem] min-w-0 rounded-full text-[12.5px]', !isFeatured && 'border-brand')}
            value={isFeatured ? '' : value}
            onChange={(e) => e.target.value && onChange(e.target.value)}
          >
            <option value="">Other runs…</option>
            {!isFeatured && !others.some((o) => o.id === value) && <option value={value}>{value.slice(0, 8)}</option>}
            {others.map((s) => (
              <option key={s.id} value={s.id}>
                {runLabel(s, chips)}
              </option>
            ))}
          </select>
        </label>
      )}
    </div>
  )
}

