import { useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import {
  ArrowRight,
  BadgeCheck,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Circle,
  CircleCheck,
  Cpu,
  FileSignature,
  Laptop,
  Library,
  Package,
  Rocket,
  ScanSearch,
  type LucideIcon,
} from 'lucide-react'

import { useMbsSkill, type MbsOverview, type MbsSetup, type MbsSetupStepId } from '@/api/mbs'
import { Panel, Skeleton } from '@/components/ui'
import { cn, formatAbsolute, formatPercent, formatRelative } from '@/lib/format'
import { count, INSTALL_CMD, INSTALL_MBS, MEASURED, ms, STATIONS, type StationId } from '@/lib/mbs'

import { CmdChip, CopyButton, HexChip } from './common'

/** Ghost show/hide button that reports its state to assistive tech. */
export function Toggle({ open, onClick, children, className }: { open: boolean; onClick: () => void; children: ReactNode; className?: string }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-expanded={open}
      className={cn(
        '-mr-1.5 inline-flex h-7 items-center gap-1.5 rounded-md px-2.5 text-[12px] font-medium whitespace-nowrap text-muted transition-colors duration-100 hover:bg-hover hover:text-fg',
        className,
      )}
    >
      {open ? <ChevronUp className="h-3.5 w-3.5" aria-hidden /> : <ChevronDown className="h-3.5 w-3.5" aria-hidden />}
      {children}
    </button>
  )
}

// ----------------------------------------------------------------- pipeline strip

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

/** Explicit choice in localStorage ('1' hidden, '0' shown); null = follow the default. */
function useChoice(key: string): [boolean | null, (v: boolean) => void] {
  const [v, setV] = useState<boolean | null>(() => {
    try {
      const s = localStorage.getItem(key)
      return s == null ? null : s === '1'
    } catch {
      return null
    }
  })
  return [
    v,
    (next: boolean) => {
      setV(next)
      try {
        localStorage.setItem(key, next ? '1' : '0')
      } catch {
        // private mode: this page only
      }
    },
  ]
}

/**
 * How MBS works as eight stations: icon + two-word label, the station's one-liner on hover.
 * Collapsed by default once the user has submitted (they know the loop by then).
 */
export function PipelineStrip({ collapsedByDefault }: { collapsedByDefault: boolean }) {
  const [choice, setChoice] = useChoice('mbs.stripHidden')
  const hidden = choice ?? collapsedByDefault
  const toggle = (
    <Toggle open={!hidden} onClick={() => setChoice(!hidden)}>
      {hidden ? 'Show' : 'Hide'}
    </Toggle>
  )
  return (
    <section aria-label="How MBS works" className="min-w-0 rounded-[10px] border border-border bg-surface shadow-card">
      <div className="flex min-h-10 items-center gap-3 px-4 py-1.5">
        <h2 className="text-[13px] font-semibold text-fg">How it works</h2>
        {hidden && (
          <ol className="hidden min-w-0 flex-1 items-center gap-1 text-subtle sm:flex" aria-label="Pipeline stations">
            {STATIONS.map((s, i) => {
              const Icon = ICON[s.id]
              return (
                <li key={s.id} className="flex items-center gap-1" title={`${s.title}: ${s.caption}`}>
                  {i > 0 && <ChevronRight className="h-3 w-3 opacity-60" aria-hidden />}
                  <Icon className="h-3.5 w-3.5" aria-hidden />
                  <span className="sr-only">{s.title}</span>
                </li>
              )
            })}
          </ol>
        )}
        <div className="ml-auto flex items-center gap-3">
          <Link to="/mbs/how-it-works" className="text-[12.5px] font-medium text-brand-text hover:underline">
            Walk through it →
          </Link>
          {toggle}
        </div>
      </div>
      {!hidden && (
        <ol className="mbs-strip grid grid-cols-4 gap-y-4 border-t border-border px-2 pt-4 pb-3.5 sm:grid-cols-8" aria-label="Pipeline stations">
          {STATIONS.map((s, i) => {
            const Icon = ICON[s.id]
            return (
              <li key={s.id} className="mbs-strip-step relative flex min-w-0 flex-col items-center gap-1.5 text-center" title={s.caption}>
                <span
                  className={cn(
                    'relative z-[1] flex h-8 w-8 items-center justify-center rounded-full border bg-surface',
                    i < 2 ? 'border-border-strong text-fg-2' : i < 5 ? 'border-run/40 text-run-ink' : 'border-ok/40 text-ok-ink',
                  )}
                >
                  <Icon className="h-4 w-4" aria-hidden />
                </span>
                <span className="px-1 text-[12px] leading-4 text-fg-2">{s.title}</span>
              </li>
            )
          })}
        </ol>
      )}
    </section>
  )
}

// ----------------------------------------------------------------- stat chips

function Chip({ label, value, title, children }: { label: string; value?: ReactNode; title?: string; children?: ReactNode }) {
  return (
    <div title={title} className="inline-flex h-8 min-w-0 items-center gap-2 rounded-full border border-border bg-surface px-3 text-[12px] shadow-card">
      <dt className="text-muted">{label}</dt>
      <dd className="tabular flex min-w-0 items-center gap-1.5 font-semibold text-fg">{value ?? children}</dd>
    </div>
  )
}

/** The ledger and verdict numbers as small chips; details on hover. */
export function StatChips({ o, now }: { o: MbsOverview; now: number }) {
  const t = o.totals
  const checked = t.nodes_hit + t.nodes_reexecuted
  const rate = t.hit_rate ?? (checked ? t.nodes_hit / checked : null)
  return (
    <dl className="flex min-w-0 flex-wrap items-center gap-2" aria-label="MBS at a glance">
      <Chip label="Ledger" title="Nodes MBS has reproduced: an append-only Merkle log (RFC 6962)">
        <span className="relative inline-flex h-1.5 w-1.5" aria-hidden>
          <span className="breathe absolute inset-0 rounded-full bg-ok" />
        </span>
        {count(o.log.size)}
        <span className="font-normal text-muted">nodes</span>
      </Chip>
      <Chip label="Root" title="Signed tree head root">
        <HexChip value={o.log.root} label="ledger root" className="-my-1 -mr-1.5" />
      </Chip>
      <Chip
        label="Hit rate"
        value={formatPercent(rate)}
        title={`${count(t.nodes_hit)} of ${count(checked)} nodes came from the ledger (30 days)`}
      />
      <Chip
        label="Median verify"
        value={o.median_verify_s != null ? ms(o.median_verify_s * 1000) : '—'}
        title={`A cold build of bingo takes ${Math.round(MEASURED.coldRecordS)} s`}
      />
      <Chip label="Verdicts" title="Accepted and rejected submissions, 30 days">
        <span className="text-ok-ink">{count(t.accepted)} ✓</span>
        <span className="text-fail-ink">{count(t.rejected)} ✗</span>
      </Chip>
      <Chip
        label="Last head"
        value={o.log.timestamp ? formatRelative(o.log.timestamp, now) : 'none yet'}
        title={o.log.timestamp ? formatAbsolute(o.log.timestamp) : 'No tree head signed yet'}
      />
    </dl>
  )
}

export function StatChipsSkeleton() {
  return (
    <div className="flex flex-wrap gap-2" aria-hidden>
      {['w-28', 'w-36', 'w-24', 'w-32', 'w-28', 'w-28'].map((w, i) => (
        <Skeleton key={i} className={cn('h-8 rounded-full', w)} />
      ))}
    </div>
  )
}

// ----------------------------------------------------------------- get started

const PR_CMD = 'mbs run && git push && mbs submit --pr <N>'

const STEP: Record<MbsSetupStepId, { label: string; why: string }> = {
  cli: { label: 'Install mbs', why: 'One binary for macOS and Linux: dashboard, setup, watch; run and submit use the recorder. `mbs setup` checks Docker, amd64 and gh.' },
  key: { label: 'Register your key', why: 'MBS only accepts tokens signed by an SSH key registered to your GitHub login.' },
  repo: { label: 'Opt in a repo', why: 'The base branch carries .mbs/pipeline.json; an admin enables the repo.' },
  submit: { label: 'First submission', why: 'Record the PR head, push, submit. MBS re-runs only nodes it has never seen.' },
  accepted: { label: 'First accepted', why: 'Accepted runs post mbs/verify ✓ on the PR and store the release binary.' },
}

function StepAction({ id, setup, install }: { id: MbsSetupStepId; setup: MbsSetup; install: string }) {
  const step = setup.steps.find((s) => s.id === id)!
  if (step.done) {
    if ((id === 'submit' || id === 'accepted') && step.ref) {
      return (
        <Link to={`/mbs/submissions/${encodeURIComponent(step.ref)}`} className="inline-flex items-center gap-1 text-[12px] text-fg-2 hover:text-fg">
          View <ArrowRight className="h-3.5 w-3.5" aria-hidden />
        </Link>
      )
    }
    const d = step.detail ?? ''
    const short = id === 'key' && d.length > 20 ? `${d.slice(0, 19)}…` : d
    return (
      <span className={cn('truncate text-[12px] text-muted', id === 'key' && 'mono')} title={d || undefined}>
        {short}
      </span>
    )
  }
  if (id === 'cli') {
    return (
      <span className="flex min-w-0 max-w-full flex-wrap items-center justify-end gap-1">
        <CmdChip cmd={`${INSTALL_MBS} && mbs setup`} label="Copy install command" className="min-w-0" />
        <CopyButton text={install} label="Python-only" variant="ghost" title="Python-only fallback: the recorder zipapp from cicd (python3 ≥ 3.9)" />
      </span>
    )
  }
  if (id === 'key') return <CmdChip cmd="mbs keys register" label="Copy register command" />
  if (id === 'repo') {
    return (
      <Link to="/mbs/repos" className="inline-flex items-center gap-1 text-[12px] text-fg-2 hover:text-fg">
        Repositories <ArrowRight className="h-3.5 w-3.5" aria-hidden />
      </Link>
    )
  }
  if (id === 'submit') return <CmdChip cmd={PR_CMD} label="Copy submit command" />
  const latest = setup.latest
  if (latest && latest.state !== 'accepted') {
    return (
      <Link to={`/mbs/submissions/${encodeURIComponent(latest.id)}`} className="inline-flex items-center gap-1 text-[12px] text-fg-2 hover:text-fg">
        Latest: {latest.state} <ArrowRight className="h-3.5 w-3.5" aria-hidden />
      </Link>
    )
  }
  return null
}

/** The signed-in user's real setup progress; each open step carries its one command. */
const NO_SETUP: MbsSetup = {
  login: null,
  linked: null,
  steps: (['cli', 'key', 'repo', 'submit', 'accepted'] as const).map((id) => ({ id, done: false })),
  done: 0,
  total: 5,
  repos: [],
  latest: null,
}

export function GetStarted({ setup: got, loading, className }: { setup: MbsSetup | null | undefined; loading: boolean; className?: string }) {
  const setup = got ?? NO_SETUP
  const skill = useMbsSkill()
  const [openSteps, setOpenSteps] = useState<boolean | null>(null)
  const [showPrompt, setShowPrompt] = useState(false)
  const install = skill.data?.install_cmd || INSTALL_CMD
  const { done, total } = setup
  const complete = done >= total
  const expanded = openSteps ?? !complete
  const next = setup.steps.find((s) => !s.done)?.id

  return (
    <Panel
      title="Get started"
      className={className}
      aside={
        got ? (
          <span className="inline-flex items-center gap-2">
            {setup.login && <span className="text-fg-2">@{setup.login}</span>}
            <span className="tabular" aria-label={`${done} of ${total} steps done`}>
              {done}/{total}
            </span>
            <span className="h-1.5 w-14 overflow-hidden rounded-full bg-track-strong" aria-hidden>
              <span className="block h-full rounded-full bg-ok transition-[width] duration-500" style={{ width: `${(done / total) * 100}%` }} />
            </span>
          </span>
        ) : undefined
      }
    >
      {loading ? (
        <div className="space-y-2 p-4">
          {Array.from({ length: 5 }, (_, i) => (
            <Skeleton key={i} className="h-7 w-full" />
          ))}
        </div>
      ) : (
        <>
          {!setup.login && (
            <p className="flex flex-wrap items-center gap-x-2 gap-y-1 border-b border-border px-4 py-2.5 text-[12.5px] text-fg-2">
              Run <code className="mono rounded-[5px] bg-selected px-1.5 py-px text-[12px] text-fg">mbs setup</code> once — this list ticks
              itself.
            </p>
          )}
          {complete && !expanded ? (
            <div className="flex items-center gap-2 px-4 py-2.5 text-[12.5px]">
              <CircleCheck className="h-4 w-4 text-ok" aria-hidden />
              <span className="text-fg">All set</span>
              <Toggle open={false} onClick={() => setOpenSteps(true)} className="ml-auto">
                Steps
              </Toggle>
            </div>
          ) : (
            <ol className="divide-y divide-row">
              {setup.steps.map((s) => {
                const isNext = s.id === next
                return (
                  <li key={s.id} className="flex min-h-11 min-w-0 flex-wrap items-center gap-x-3 gap-y-1.5 px-4 py-2">
                    <span className="flex min-w-0 flex-1 basis-[11rem] items-center gap-2.5" title={STEP[s.id].why}>
                      {s.done ? (
                        <CircleCheck className="h-4 w-4 shrink-0 text-ok" aria-hidden />
                      ) : (
                        <Circle className={cn('h-4 w-4 shrink-0', isNext ? 'text-run' : 'text-idle')} strokeWidth={isNext ? 2.5 : 2} aria-hidden />
                      )}
                      <span className={cn('truncate text-[13px]', s.done ? 'text-fg-2' : 'font-medium text-fg')}>{STEP[s.id].label}</span>
                      <span className="sr-only">{s.done ? '(done)' : '(to do)'}</span>
                    </span>
                    <span className="flex min-w-0 max-w-full justify-end">
                      <StepAction id={s.id} setup={setup} install={install} />
                    </span>
                  </li>
                )
              })}
            </ol>
          )}
          <div className="flex flex-wrap items-center gap-2 border-t border-border px-4 py-2.5">
            <span className="mr-auto text-[12px] text-muted" title="On phi it installs from the hub; anywhere else the agent writes the embedded SKILL.md">
              Agent skill
            </span>
            <CopyButton text={skill.data?.setup_prompt} label="Copy prompt" />
            <Toggle open={showPrompt} onClick={() => setShowPrompt(!showPrompt)}>
              {showPrompt ? 'Hide prompt' : 'Show prompt'}
            </Toggle>
          </div>
          {showPrompt && (
            <div className="px-4 pb-3">
              {skill.isLoading ? (
                <Skeleton className="h-32 w-full" />
              ) : skill.data ? (
                <pre className="mbs-code max-h-72 overflow-y-auto" aria-label="Agent setup prompt">
                  {skill.data.setup_prompt}
                </pre>
              ) : (
                <p className="text-[12.5px] text-muted">The prompt is not available on this server.</p>
              )}
            </div>
          )}
        </>
      )}
    </Panel>
  )
}
