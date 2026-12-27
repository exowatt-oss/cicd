import { CircleX } from 'lucide-react'

import type { MbsReject, MbsTiers } from '@/api/mbs'
import { cn } from '@/lib/format'
import { ms, tierSegments, type TierSegment } from '@/lib/mbs'

const COLOR: Record<TierSegment['key'], string> = {
  t0a: 'var(--ph-setup)',
  t1: 'var(--ph-install)',
  t0b: 'var(--ph-test)',
  upload: 'var(--ph-publish)',
  t2: 'var(--ph-build)',
}

/** Which segment a rejected tier points at ("T0" means T0b once T1 has run). */
function failedKey(reject: MbsReject | null | undefined, segs: TierSegment[]): TierSegment['key'] | null {
  if (!reject) return null
  const t = reject.tier.toUpperCase()
  if (t === 'T0A') return 't0a'
  if (t === 'T0B') return 't0b'
  if (t === 'T0') return segs.some((s) => s.key === 't0b') ? 't0b' : 't0a'
  if (t === 'T1') return 't1'
  if (t === 'UPLOAD') return 'upload'
  if (t === 'T2') return 't2'
  return null
}

/**
 * The tiers of one verification as one proportional bar, in the order they ran. Tiny tiers
 * (T1 is ~9 ms next to a 56 s T2) keep a sliver so they stay visible; every value is printed.
 */
export function TierTimeline({ tiers, reject, className }: { tiers: MbsTiers | null | undefined; reject?: MbsReject | null; className?: string }) {
  const segs = tierSegments(tiers)
  if (!segs.length) return <p className={cn('text-[13px] text-muted', className)}>No timings recorded yet.</p>
  const sum = segs.reduce((a, s) => a + s.ms, 0)
  const total = tiers?.total_ms ?? sum
  const bad = failedKey(reject, segs)
  return (
    <div className={cn('min-w-0', className)}>
      <div className="flex items-baseline justify-between gap-3 text-[12px] text-muted">
        <span>Time in each tier, as it ran</span>
        <span>
          Total <span className="tabular font-semibold text-fg">{ms(total)}</span>
        </span>
      </div>
      <div
        className="mt-2 flex h-3.5 w-full gap-[2px] overflow-hidden rounded-[4px]"
        role="img"
        aria-label={`Tier timeline: ${segs.map((s) => `${s.label} ${ms(s.ms)}`).join(', ')}; total ${ms(total)}`}
      >
        {segs.map((s) => (
          <span
            key={s.key}
            className={cn('relative h-full min-w-[4px]', bad === s.key && 'outline-2 -outline-offset-2 outline-fail')}
            style={{ flex: `${sum > 0 ? s.ms / sum : 1} 1 0px`, background: COLOR[s.key] }}
            title={`${s.label}: ${ms(s.ms)}`}
          />
        ))}
      </div>
      <ul className="mt-3 grid grid-cols-[repeat(auto-fill,minmax(150px,1fr))] gap-x-4 gap-y-2">
        {segs.map((s) => (
          <li key={s.key} className="min-w-0 text-[12px]">
            <div className="flex items-center gap-1.5">
              <span className="inline-block h-2 w-2 shrink-0 rounded-[2px]" style={{ background: COLOR[s.key] }} aria-hidden />
              <span className="font-medium text-fg">{s.label}</span>
              {bad === s.key && (
                <span className="inline-flex items-center gap-0.5 text-fail-ink">
                  <CircleX className="h-3.5 w-3.5" aria-hidden />
                  rejected
                </span>
              )}
              <span className="tabular ml-auto text-fg-2">{ms(s.ms)}</span>
            </div>
            <div className="truncate pl-3.5 text-subtle">{s.what}</div>
          </li>
        ))}
      </ul>
      {tiers?.t2_sum_ms != null && tiers.t2_wall_ms != null && tiers.t2_sum_ms > tiers.t2_wall_ms && (
        <p className="mt-3 text-[12px] text-muted">
          T2 ran its nodes in parallel: <span className="tabular text-fg-2">{ms(tiers.t2_sum_ms)}</span> of node time in{' '}
          <span className="tabular text-fg-2">{ms(tiers.t2_wall_ms)}</span> of wall time. Verify latency is the slowest node.
        </p>
      )}
    </div>
  )
}
