import type { CSSProperties, ReactNode } from 'react'
import {
  BadgeCheck,
  CircleCheck,
  CircleMinus,
  CircleX,
  Cpu,
  FileSignature,
  Laptop,
  Library,
  LoaderCircle,
  Package,
  Rocket,
  ScanSearch,
  type LucideIcon,
} from 'lucide-react'

import './mbs.css'

import { cn } from '@/lib/format'
import { STATIONS, type StationId, type StationState } from '@/lib/mbs'

const ICON: Record<StationId, LucideIcon> = {
  local: Laptop,
  token: FileSignature,
  t0: ScanSearch,
  t1: Library,
  t2: Cpu,
  check: BadgeCheck,
  artifact: Package,
  deploy: Rocket,
}

const STATE_LABEL: Record<StationState, string> = {
  idle: 'not run',
  active: 'running',
  ok: 'passed',
  fail: 'rejected here',
  skip: 'not reached',
}

function Mark({ state }: { state: StationState }) {
  if (state === 'idle') return null
  const [Icon, cls] =
    state === 'ok'
      ? [CircleCheck, 'text-ok']
      : state === 'fail'
        ? [CircleX, 'text-fail']
        : state === 'active'
          ? [LoaderCircle, 'text-run spin']
          : [CircleMinus, 'text-subtle']
  return (
    <span className="mbs-station__badge" aria-hidden>
      <Icon className={cn('h-3.5 w-3.5', cls)} strokeWidth={2.25} />
    </span>
  )
}

/**
 * The eight steps of an MBS verification as one rail with a travelling token.
 *
 * - `loop`: the intro. A CSS-only pulse runs left → right every 6 s, lighting each station as it
 *   passes and ending on the orange deploy station; hovering or focusing pauses it, and
 *   `prefers-reduced-motion` shows the rail still.
 * - `replay`: driven by `states` + `progress` (0–1 along the rail) — the Try it demo walks the
 *   token to the tier that rejects.
 *
 * Horizontal from `md` up, a vertical list below it; it never scrolls sideways.
 */
export function Pipeline({
  mode,
  states,
  progress = 0,
  notes,
  done = false,
  label = 'How MBS works, in eight steps',
  zones = true,
  className,
}: {
  mode: 'loop' | 'replay'
  states?: StationState[]
  progress?: number
  /** Per-station caption overrides (e.g. the tier's measured time in a replay). */
  notes?: (ReactNode | undefined)[]
  done?: boolean
  label?: string
  zones?: boolean
  className?: string
}) {
  const failed = states?.includes('fail')
  const allOk = !!states && states.every((s) => s === 'ok' || s === 'skip') && done
  return (
    <div
      className={cn('mbs-rail', className)}
      data-mode={mode}
      data-done={done}
      style={{ '--progress': Math.max(0, Math.min(1, progress)) } as CSSProperties}
    >
      {zones && (
        <div className="mbs-zones" aria-hidden>
          <div className="mbs-zone" style={{ gridColumn: 'span 2' }}>
            Your machine
          </div>
          <div className="mbs-zone" style={{ gridColumn: 'span 3' }}>
            MBS verifier
          </div>
          <div className="mbs-zone" style={{ gridColumn: 'span 3' }}>
            GitHub and deploy
          </div>
        </div>
      )}
      <div className="mbs-rail__body">
      <div className="mbs-rail__track" aria-hidden>
        {mode === 'replay' && <div className="mbs-rail__fill" data-tone={failed ? 'fail' : allOk ? 'ok' : 'run'} />}
        <div className="mbs-rail__runner">
          <div className="mbs-rail__dot" />
        </div>
      </div>
      <ol className="mbs-rail__stations" aria-label={label}>
        {STATIONS.map((s, i) => {
          const Icon = ICON[s.id]
          const st: StationState = states?.[i] ?? 'idle'
          return (
            <li
              key={s.id}
              className="mbs-station"
              data-state={mode === 'replay' ? st : undefined}
              data-last={i === STATIONS.length - 1}
              style={{ '--i': i } as CSSProperties}
              title={s.caption}
            >
              <span className="mbs-station__node">
                <Icon className="h-[17px] w-[17px]" strokeWidth={1.75} aria-hidden />
                {mode === 'replay' && <Mark state={st} />}
              </span>
              <span className="mbs-station__text">
                <span className="mbs-station__step block pt-2" aria-hidden>
                  {i + 1}
                </span>
                <span className="mbs-station__title block">{s.title}</span>
                {/* replay: only measured notes under the title; the station's one-liner is the tooltip */}
                {(notes?.[i] ?? (mode === 'loop' ? s.caption : null)) && (
                  <span className="mbs-station__caption block">{notes?.[i] ?? s.caption}</span>
                )}
                {mode === 'replay' && <span className="sr-only">{`: ${STATE_LABEL[st]}`}</span>}
              </span>
            </li>
          )
        })}
      </ol>
      </div>
    </div>
  )
}
