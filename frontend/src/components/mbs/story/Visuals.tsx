import type { ReactNode } from 'react'
import { ArrowRight, BadgeCheck, Box, CircleCheck, CircleX, Cpu, FileCode2, Fingerprint, Laptop, Package, Rocket, Settings2, ShieldAlert, Wrench } from 'lucide-react'
import { Link } from 'react-router-dom'

import type { MbsSavings, MbsSubmission } from '@/api/mbs'
import { cn } from '@/lib/format'
import { bytes, count, hex12, ms } from '@/lib/mbs'
import { checkSecs, nodeParts, secs, type Forgery, type ReRun } from '@/lib/mbsStory'

import { BasisTag } from './SavingsBars'

// ----------------------------------------------------------------- small pieces

function Chip({ icon, label, value, tone, i = 0 }: { icon: ReactNode; label: string; value: ReactNode; tone?: 'ok' | 'run' | 'fail'; i?: number }) {
  return (
    <div
      className={cn(
        'story-card flex min-w-0 items-center gap-3 !px-3.5 !py-2.5',
        tone === 'ok' && 'border-ok/40',
        tone === 'run' && 'border-run/40',
        tone === 'fail' && 'border-fail/40',
      )}
      style={{ ['--i' as string]: i }}
    >
      <span
        className={cn(
          'flex h-8 w-8 shrink-0 items-center justify-center rounded-full',
          tone === 'ok' ? 'bg-ok-soft text-ok-ink' : tone === 'run' ? 'bg-run-soft text-run-ink' : tone === 'fail' ? 'bg-fail-soft text-fail-ink' : 'bg-selected text-fg-2',
        )}
        aria-hidden
      >
        {icon}
      </span>
      <span className="min-w-0">
        <span className="block truncate text-[12px] text-muted">{label}</span>
        <span className="tabular block truncate text-[15px] font-semibold text-fg">{value}</span>
      </span>
    </div>
  )
}

function Hash({ value, tone, strike }: { value: string; tone?: 'ok' | 'fail'; strike?: boolean }) {
  return (
    <code
      className={cn(
        'mono inline-flex rounded-[6px] px-2 py-0.5 text-[13px] font-medium',
        tone === 'ok' ? 'bg-ok-soft text-ok-ink' : tone === 'fail' ? 'bg-fail-soft text-fail-ink' : 'bg-selected text-fg-2',
        strike && 'line-through decoration-2',
      )}
    >
      {value}
    </code>
  )
}

// ----------------------------------------------------------------- 1 · the problem

/** Every push: Roadrunner re-checks everything; then the deploy compiles everything again. */
export function ProblemLanes({ s, tree }: { s: MbsSavings | null | undefined; tree: ReactNode }) {
  const full = s?.ci.full ?? null
  const compile = s?.deploy.compile ?? null
  const max = Math.max(full?.secs ?? 0, compile?.median_s ?? 0, 1)
  return (
    <div className="flex min-w-0 flex-col gap-5">
      <div className="story-card min-w-0" style={{ ['--i' as string]: 0 }}>
        <div className="mb-3 flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1">
          <span className="text-[13px] font-semibold text-fg">Every PR</span>
          <span className="text-[12.5px] text-muted">Roadrunner rebuilds and re-checks every step</span>
          {full && (
            <span className="ml-auto flex items-center gap-2">
              <span className="tabular text-[15px] font-semibold text-fg">{secs(full.secs)}</span>
              <BasisTag basis="measured" />
            </span>
          )}
        </div>
        {tree}
      </div>
      <div className="story-card min-w-0" style={{ ['--i' as string]: 1 }}>
        <div className="mb-3 flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1">
          <span className="text-[13px] font-semibold text-fg">Every deploy</span>
          <span className="text-[12.5px] text-muted">compiles the same code again</span>
          {compile && (
            <span className="ml-auto flex items-center gap-2">
              <span className="tabular text-[15px] font-semibold text-fg">{secs(compile.median_s)}</span>
              <BasisTag basis="estimated" />
            </span>
          )}
        </div>
        <div className="story-lane-bar" data-tone="work" style={{ ['--w' as string]: `${compile && full ? (compile.median_s / max) * 100 : 100}%` }} aria-hidden />
        {(full || compile) && (
          <p className="mt-2.5 text-[11.5px] text-subtle">
            {full && `PR: Roadrunner #${full.number}, the same code with every check. `}
            {compile && `Deploy: median of ${compile.n} bingo deploys that compiled.`}
          </p>
        )}
      </div>
    </div>
  )
}

// ----------------------------------------------------------------- 2 · one box

/** One build step as a box: what goes in is fingerprinted; what comes out is hashed. */
export function BoxAnatomy({ name, fingerprint, output, outputText, total }: { name: string; fingerprint: string; output: string; outputText?: string; total?: number | null }) {
  const p = nodeParts(name)
  const inputs = [
    { icon: <FileCode2 className="h-3.5 w-3.5" />, label: 'Source files' },
    { icon: <Settings2 className="h-3.5 w-3.5" />, label: 'Flags' },
    { icon: <Wrench className="h-3.5 w-3.5" />, label: 'Toolchain' },
    { icon: <Box className="h-3.5 w-3.5" />, label: 'Upstream outputs' },
  ]
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <div className="grid min-w-0 grid-cols-1 items-center gap-3 sm:grid-cols-[minmax(0,0.9fr)_auto_minmax(0,1.2fr)_auto_minmax(0,0.9fr)]">
        <ul className="story-card flex min-w-0 flex-col gap-1.5 !py-3" style={{ ['--i' as string]: 0 }} aria-label="Inputs">
          <li className="story-eyebrow !mb-1">Inputs</li>
          {inputs.map((x) => (
            <li key={x.label} className="flex items-center gap-2 text-[12.5px] text-fg-2">
              <span className="text-subtle" aria-hidden>
                {x.icon}
              </span>
              {x.label}
            </li>
          ))}
        </ul>
        <ArrowRight className="story-flow-arrow mx-auto h-5 w-5 rotate-90 self-center sm:rotate-0" aria-hidden />
        <div className="story-card border-brand/50 !py-4 text-center" style={{ ['--i' as string]: 1 }}>
          <p className="story-eyebrow">One build step</p>
          <p className="mono text-[15px] font-medium text-fg">
            {p.what}
            {p.target && <span className="text-muted">: {p.target}</span>}
          </p>
          <p className="mt-2.5 flex items-center justify-center gap-1.5 text-[12px] text-muted">
            <Fingerprint className="h-3.5 w-3.5 text-brand-text" aria-hidden />
            fingerprint <Hash value={fingerprint} />
          </p>
        </div>
        <ArrowRight className="story-flow-arrow mx-auto h-5 w-5 rotate-90 self-center sm:rotate-0" aria-hidden />
        <div className="story-card !py-3" style={{ ['--i' as string]: 2 }}>
          <p className="story-eyebrow">Output</p>
          <Hash value={output} tone="ok" />
          {outputText && <p className="mt-2 text-[12px] text-muted">“{outputText}”</p>}
        </div>
      </div>
      {total ? (
        <p className="text-[12.5px] text-muted">
          <Laptop className="mr-1.5 inline h-4 w-4 align-[-3px] text-subtle" aria-hidden />
          On your machine, in the same container as CI: <span className="tabular font-semibold text-fg">{count(total)}</span> boxes for one bingo run.
        </p>
      ) : null}
    </div>
  )
}

// ----------------------------------------------------------------- 4 · server checks

export function CheckChips({ v }: { v: MbsSubmission }) {
  const t = v.tiers ?? {}
  return (
    <div className="grid min-w-0 grid-cols-1 gap-2.5 sm:grid-cols-3">
      <Chip i={0} tone="ok" icon={<BadgeCheck className="h-4 w-4" />} label="Signature + GitHub checks" value={ms(t.t0a_ms)} />
      <Chip i={1} tone="ok" icon={<Fingerprint className="h-4 w-4" />} label="Every box's structure" value={ms(t.t0b_ms)} />
      <Chip i={2} tone="ok" icon={<CircleCheck className="h-4 w-4" />} label="Ledger lookup" value={ms(t.t1_ms)} />
    </div>
  )
}

export function KnownStat({ v }: { v: MbsSubmission }) {
  const pct = v.nodes ? v.hits / v.nodes : 0
  return (
    <div className="flex min-w-0 flex-wrap items-end gap-x-6 gap-y-2">
      <div>
        <p className="story-eyebrow">Already in the ledger</p>
        <p className="story-big">
          {count(v.hits)} <span className="text-[16px] font-medium text-muted">of {count(v.nodes)}</span>
        </p>
      </div>
      <div>
        <p className="story-eyebrow">New</p>
        <p className="story-big text-run-ink">{count(v.frontier)}</p>
      </div>
      <div>
        <p className="story-eyebrow">Server time</p>
        <p className="story-big">{secs(checkSecs(v))}</p>
      </div>
      <span className="sr-only">{`${Math.round(pct * 1000) / 10}% of the boxes were already known.`}</span>
    </div>
  )
}

// ----------------------------------------------------------------- 5 · re-run only what is new

/** Re-running only the new boxes vs every box (the repo's first, empty-ledger run). Both recorded. */
export function RerunCompare({ fresh, nodes, t2Ms, full }: { fresh: number; nodes: number; t2Ms: number | null | undefined; full: { nodes: number; ms: number } | null }) {
  const max = Math.max(full?.ms ?? 0, t2Ms ?? 0, 1)
  return (
    <div className="story-card min-w-0" style={{ ['--i' as string]: 0 }}>
      <p className="story-eyebrow flex items-center gap-1.5">
        <Cpu className="h-3.5 w-3.5" aria-hidden /> Sandbox on our build machines
      </p>
      <div className="mt-2 flex flex-col gap-3">
        {full && (
          <div className="min-w-0">
            <div className="mb-1 flex items-baseline justify-between gap-3 text-[12.5px]">
              <span className="text-muted">Re-run every box ({count(full.nodes)}, first run)</span>
              <span className="tabular font-semibold text-fg">{ms(full.ms)}</span>
            </div>
            <div className="story-lane-bar" style={{ ['--w' as string]: `${(full.ms / max) * 100}%` }} aria-hidden />
          </div>
        )}
        <div className="min-w-0">
          <div className="mb-1 flex items-baseline justify-between gap-3 text-[12.5px]">
            <span className="text-muted">
              Re-run only the <span className="font-semibold text-run-ink">{count(fresh)}</span> new of {count(nodes)}
            </span>
            <span className="tabular font-semibold text-fg">{ms(t2Ms)}</span>
          </div>
          <div className="story-lane-bar" data-tone="run" style={{ ['--w' as string]: `${((t2Ms ?? 0) / max) * 100}%` }} aria-hidden />
        </div>
      </div>
    </div>
  )
}

/** A recorded forgery: correctly signed, one output rewritten; the rebuild disagrees. */
export function TamperCard({ f, href, i = 1 }: { f: Forgery; href?: string; i?: number }) {
  return (
    <div className="story-card min-w-0" data-tone="fail" style={{ ['--i' as string]: i }}>
      <p className="story-eyebrow flex items-center gap-1.5 !text-fail-ink">
        <ShieldAlert className="h-3.5 w-3.5" aria-hidden /> A real forgery
      </p>
      <p className="mono mt-1 text-[13px] font-medium text-fg">{f.node}</p>
      <dl className="mt-3 grid min-w-0 grid-cols-[auto_minmax(0,1fr)] items-center gap-x-3 gap-y-2 text-[12.5px]">
        <dt className="text-muted">Claimed</dt>
        <dd className="flex min-w-0 flex-wrap items-center gap-2">
          <Hash value={f.claimed} tone="fail" strike />
          {f.claimedText && <span className="text-muted">“{f.claimedText}”</span>}
        </dd>
        <dt className="text-muted">Rebuilt</dt>
        <dd className="flex min-w-0 flex-wrap items-center gap-2">
          <Hash value={f.rebuilt} tone="ok" />
          {f.rebuiltText && <span className="text-muted">“{f.rebuiltText}”</span>}
        </dd>
      </dl>
      <p className="mt-3 flex items-center gap-1.5 text-[13px] font-semibold text-fail-ink">
        <CircleX className="h-4 w-4" aria-hidden />
        Doesn’t match: rejected
        {href && (
          <Link to={href} className="ml-auto text-[12px] font-medium text-muted hover:text-fg hover:underline">
            See the run
          </Link>
        )}
      </p>
    </div>
  )
}

// ----------------------------------------------------------------- 6 · ship it

function FlowStep({ icon, title, children, tone, i }: { icon: ReactNode; title: string; children: ReactNode; tone?: 'ok' | 'brand' | 'idle'; i: number }) {
  return (
    <div className={cn('story-card flex min-w-0 flex-1 flex-col gap-1.5', tone === 'ok' && 'border-ok/40', tone === 'brand' && 'border-brand/50', tone === 'idle' && 'opacity-60')} style={{ ['--i' as string]: i }}>
      <span className={cn('flex h-9 w-9 items-center justify-center rounded-full', tone === 'ok' ? 'bg-ok-soft text-ok-ink' : tone === 'brand' ? 'bg-brand-soft text-brand-text' : 'bg-selected text-muted')} aria-hidden>
        {icon}
      </span>
      <p className="text-[13px] font-semibold text-fg">{title}</p>
      <div className="min-w-0 text-[12.5px] text-muted">{children}</div>
    </div>
  )
}

/** Accepted → the PR check goes green → the binary is stored by tree → the deploy pulls it. */
export function ShipFlow({ v, s }: { v: MbsSubmission; s: MbsSavings | null | undefined }) {
  const ok = v.state === 'accepted'
  const rel = v.release
  const d = s?.deploy
  const pulled = ok && d?.this && d.pulled
  return (
    <div className="flex min-w-0 flex-col items-stretch gap-2 sm:flex-row">
      <FlowStep i={0} tone={ok ? 'ok' : 'idle'} icon={ok ? <CircleCheck className="h-4.5 w-4.5" /> : <CircleX className="h-4.5 w-4.5" />} title={ok ? 'mbs/verify ✓' : 'mbs/verify ✗'}>
        {ok ? `${count(v.nodes)} nodes · ${count(v.hits)} ledger · ${count(v.frontier)} re-run` : 'The PR check stays red.'}
      </FlowStep>
      <ArrowRight className="story-flow-arrow mx-auto h-5 w-5 rotate-90 self-center sm:rotate-0" aria-hidden />
      <FlowStep i={1} tone={ok && rel ? 'brand' : 'idle'} icon={<Package className="h-4.5 w-4.5" />} title={ok && rel ? 'Verified binary' : 'No binary'}>
        {ok && rel ? (
          <>
            <code className="mono text-[12px] text-fg-2">{hex12(rel.sha256)}</code> · {bytes(rel.size)}
          </>
        ) : (
          'Nothing is stored for a rejected run.'
        )}
      </FlowStep>
      <ArrowRight className="story-flow-arrow mx-auto h-5 w-5 rotate-90 self-center sm:rotate-0" aria-hidden />
      <FlowStep i={2} tone={pulled ? 'brand' : 'idle'} icon={<Rocket className="h-4.5 w-4.5" />} title={pulled ? 'Deploy pulls it' : ok ? 'Deploy' : 'Nothing deployed'}>
        {pulled && d?.this ? (
          <>
            Installed in <span className="tabular font-semibold text-fg">{secs(d.this.secs)}</span>, no compile
          </>
        ) : ok && d?.this && d.pulled === false ? (
          'This deploy compiled: it ran before the binary existed.'
        ) : ok ? (
          'Not deployed yet. The next deploy of this tree pulls it.'
        ) : (
          'The forged result never reached a deploy.'
        )}
      </FlowStep>
    </div>
  )
}

// ----------------------------------------------------------------- walkthrough: the re-run nodes

export function ReRunList({ items, limit = 8 }: { items: ReRun[]; limit?: number }) {
  const shown = items.slice(0, limit)
  const max = Math.max(1, ...shown.map((r) => r.secs ?? 0))
  return (
    <ol className="story-card flex min-w-0 flex-col gap-1.5 !py-3" aria-label="Re-run nodes">
      {shown.map((r, i) => {
        const p = nodeParts(r.name)
        const bad = r.st === 'mismatch' || r.st === 'error'
        return (
          <li key={`${r.name}-${i}`} className="grid min-w-0 grid-cols-[minmax(0,1fr)_3.25rem] items-center gap-3 text-[12.5px] sm:grid-cols-[minmax(0,1fr)_minmax(2.5rem,9rem)_3.25rem]">
            <span className="flex min-w-0 items-center gap-1.5">
              {bad ? <CircleX className="h-3.5 w-3.5 shrink-0 text-fail" aria-label="did not reproduce" /> : <CircleCheck className="h-3.5 w-3.5 shrink-0 text-ok" aria-label="reproduced" />}
              <span className={cn('mono truncate', bad ? 'font-medium text-fail-ink' : 'text-fg-2')}>
                {p.what}
                {p.target && <span className="text-fg">:{p.target}</span>}
                {p.detail && <span className="text-subtle">:{p.detail}</span>}
              </span>
            </span>
            <span className="hidden h-1.5 overflow-hidden rounded-full bg-track sm:block" aria-hidden>
              <span className={cn('block h-full rounded-full', bad ? 'bg-fail' : 'bg-run')} style={{ width: `${((r.secs ?? 0) / max) * 100}%` }} />
            </span>
            <span className="tabular text-right text-muted">{r.secs != null ? secs(r.secs) : '—'}</span>
          </li>
        )
      })}
      {items.length > shown.length && <li className="pt-1 text-[12px] text-subtle">and {count(items.length - shown.length)} more</li>}
    </ol>
  )
}

// ----------------------------------------------------------------- walkthrough: key facts

export function Facts({ items }: { items: [ReactNode, ReactNode][] }) {
  return (
    <dl className="flex min-w-0 flex-wrap gap-x-8 gap-y-2 text-[12.5px]">
      {items.map(([k, v], i) => (
        <div key={i} className="flex min-w-0 items-baseline gap-2">
          <dt className="text-muted">{k}</dt>
          <dd className="min-w-0 truncate text-fg-2">{v}</dd>
        </div>
      ))}
    </dl>
  )
}
