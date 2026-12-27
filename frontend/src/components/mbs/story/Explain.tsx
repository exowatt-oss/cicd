import type { ReactNode } from 'react'
import {
  ArrowRight,
  Boxes,
  CircleCheck,
  CircleX,
  Clock,
  FileCode2,
  FlaskConical,
  GitPullRequest,
  Hash,
  KeyRound,
  Laptop,
  ListChecks,
  Lock,
  MemoryStick,
  Network,
  RotateCcw,
  Rocket,
  ScrollText,
  ShieldCheck,
  Snowflake,
  Terminal,
  Wrench,
} from 'lucide-react'

import type { MbsSavings } from '@/api/mbs'
import { cn } from '@/lib/format'
import { count, hex12, ms, repoShortName } from '@/lib/mbs'
import { kindInfo, merkleLevels, shortCommand, TEST_KINDS, type BoxParts, type CrossReuse, type Figure, type OriginView, type RepoRuns, type RunPoint, type StageWork, type TestBoxes, type ThreeFigures, type Weekly, type WorkView } from '@/lib/mbsExplain'
import { secs, SLOW_T2, SLOW_T2_NOTE, TEST_INPUTS, type KindBox, type PushToGreen as Green } from '@/lib/mbsStory'
import { useWidth } from '@/lib/useWidth'

import { BasisTag } from './SavingsBars'

const at = (i: number) => ({ ['--i' as string]: i })

function HashChip({ value, tone, title }: { value: string; tone?: 'ok' | 'run' | 'brand'; title?: string }) {
  return (
    <code
      title={title}
      className={cn(
        'mono inline-flex max-w-full truncate rounded-[6px] px-2 py-0.5 text-[12.5px] font-medium',
        tone === 'ok' ? 'bg-ok-soft text-ok-ink' : tone === 'run' ? 'bg-run-soft text-run-ink' : tone === 'brand' ? 'bg-brand-soft text-brand-text' : 'bg-selected text-fg-2',
      )}
    >
      {value}
    </code>
  )
}

function Round({ icon, tone }: { icon: ReactNode; tone?: 'ok' | 'run' | 'fail' | 'brand' | 'warn' }) {
  return (
    <span
      className={cn(
        'flex h-9 w-9 shrink-0 items-center justify-center rounded-full',
        tone === 'ok' ? 'bg-ok-soft text-ok-ink' : tone === 'run' ? 'bg-run-soft text-run-ink' : tone === 'fail' ? 'bg-fail-soft text-fail-ink' : tone === 'brand' ? 'bg-brand-soft text-brand-text' : tone === 'warn' ? 'bg-warn-soft text-warn-ink' : 'bg-selected text-fg-2',
      )}
      aria-hidden
    >
      {icon}
    </span>
  )
}

/** What a slide shows when its data is not there (loading, or this server lacks it). */
export function Missing({ what }: { what: string }) {
  return <p className="text-[13px] text-muted">{what}</p>
}

// ================================================================= why

/** Shared CI adds waiting on top of the work: a queue, cold caches, one VM's memory. */
export function SharedCi() {
  const items = [
    { icon: <Clock className="h-4.5 w-4.5" />, title: 'Queue', line: 'Waits for a free build engine.' },
    { icon: <Snowflake className="h-4.5 w-4.5" />, title: 'Cold cache', line: 'A fresh engine starts with nothing built.' },
    { icon: <MemoryStick className="h-4.5 w-4.5" />, title: 'Memory', line: 'Big builds share one VM’s memory.' },
  ]
  return (
    <ul className="grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-3" aria-label="What shared CI adds">
      {items.map((x, i) => (
        <li key={x.title} className="story-card flex min-w-0 flex-col gap-2" style={at(i)}>
          <Round icon={x.icon} tone="warn" />
          <p className="text-[14px] font-semibold text-fg">{x.title}</p>
          <p className="text-[12.5px] text-muted">{x.line}</p>
        </li>
      ))}
    </ul>
  )
}

/** One change, built three times: on the laptop, in the PR check, in the deploy. Bars share one scale. */
export function BuiltThrice({ s }: { s: MbsSavings | null | undefined }) {
  const full = s?.ci.full ?? null
  const compile = s?.deploy.compile ?? null
  const rows: { icon: ReactNode; who: string; what: string; secs?: number | null; basis?: 'measured' | 'estimated' }[] = [
    { icon: <Laptop className="h-4.5 w-4.5" />, who: 'Your machine', what: 'You build and test it' },
    { icon: <GitPullRequest className="h-4.5 w-4.5" />, who: 'The PR check', what: 'CI builds and tests it again', secs: full?.secs, basis: 'measured' },
    { icon: <Rocket className="h-4.5 w-4.5" />, who: 'The deploy', what: 'Compiles it a third time', secs: compile?.median_s, basis: 'estimated' },
  ]
  const max = Math.max(1, ...rows.map((r) => r.secs ?? 0))
  return (
    <ol className="flex min-w-0 flex-col gap-2.5" aria-label="The same code, built three times">
      {rows.map((r, i) => (
        <li key={r.who} className="story-card flex min-w-0 items-center gap-3 !py-3" style={at(i)}>
          <Round icon={r.icon} />
          <span className="min-w-0 flex-1">
            <span className="block text-[13.5px] font-semibold text-fg">{r.who}</span>
            <span className="block text-[12.5px] text-muted">{r.what}</span>
          </span>
          {r.secs != null ? (
            <>
              <span className="story-lane-bar hidden w-28 sm:block" data-tone="work" style={{ ['--w' as string]: `${(r.secs / max) * 100}%`, background: 'var(--track)' }} aria-hidden />
              <span className="flex shrink-0 items-center gap-2">
                <span className="tabular text-[14px] font-semibold text-fg">{secs(r.secs)}</span>
                {r.basis && <BasisTag basis={r.basis} />}
              </span>
            </>
          ) : (
            <span className="shrink-0 text-[12px] text-subtle">before you push</span>
          )}
        </li>
      ))}
    </ol>
  )
}

/** Do the work once → prove it → reuse it three ways. */
export function OnceFlow() {
  const uses = [
    { icon: <GitPullRequest className="h-4 w-4" />, label: 'The PR check' },
    { icon: <RotateCcw className="h-4 w-4" />, label: 'Every re‑run' },
    { icon: <Rocket className="h-4 w-4" />, label: 'The deploy' },
  ]
  return (
    <div className="grid min-w-0 grid-cols-1 items-center gap-3 sm:grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)_auto_minmax(0,1.1fr)]">
      <div className="story-card text-center" style={at(0)}>
        <p className="story-eyebrow">1 · Do it once</p>
        <p className="text-[13.5px] font-semibold text-fg">On any machine</p>
        <p className="mt-1 text-[12px] text-muted">yours, a teammate’s, CI</p>
      </div>
      <ArrowRight className="story-flow-arrow mx-auto h-5 w-5 rotate-90 sm:rotate-0" aria-hidden />
      <div className="story-card border-brand/50 text-center" style={at(1)}>
        <p className="story-eyebrow">2 · Prove it</p>
        <p className="flex items-center justify-center gap-1.5 text-[13.5px] font-semibold text-fg">
          <ShieldCheck className="h-4 w-4 text-brand-text" aria-hidden /> Every box checked
        </p>
        <p className="mt-1 text-[12px] text-muted">in the ledger, or re‑run on our machines</p>
      </div>
      <ArrowRight className="story-flow-arrow mx-auto h-5 w-5 rotate-90 sm:rotate-0" aria-hidden />
      <ul className="story-card flex flex-col gap-2" style={at(2)} aria-label="Reused by">
        <li className="story-eyebrow !mb-0">3 · Reuse it</li>
        {uses.map((u) => (
          <li key={u.label} className="flex items-center gap-2 text-[13px] text-fg">
            <CircleCheck className="h-4 w-4 shrink-0 text-ok" aria-hidden />
            {u.label}
          </li>
        ))}
      </ul>
    </div>
  )
}

// ================================================================= one box

/**
 * The kinds of box in a run: what each does and how many there are. The test kinds are always listed;
 * when this run has none, their counts come from `tests` (the newest run with test boxes), tagged with its repo.
 */
export function KindMap({ boxes, tests }: { boxes: KindBox[]; tests?: TestBoxes | null }) {
  const max = Math.max(1, ...boxes.map((b) => b.total))
  const has = new Set(boxes.map((b) => b.kind))
  const extra = TEST_KINDS.filter((k) => !has.has(k))
  return (
    <ul className="story-card flex min-w-0 flex-col gap-2 !py-3.5" aria-label="Kinds of box">
      {boxes.map((b, i) => (
        <li key={b.kind} className="story-kindrow" style={at(i)}>
          <code className="mono truncate text-[12.5px] font-medium text-fg">{b.kind}</code>
          <span className="text-[12.5px] leading-snug text-muted sm:truncate">{kindInfo(b.kind).does}</span>
          <span className="story-kindbar" aria-hidden>
            <span style={{ width: `${Math.max(1.5, (b.total / max) * 100)}%` }} />
          </span>
          <span className="tabular text-right text-[13px] font-semibold text-fg">{count(b.total)}</span>
        </li>
      ))}
      {extra.map((k, i) => (
        <li key={k} className="story-kindrow story-kindrow-test" style={at(boxes.length + i)}>
          <code className="mono truncate text-[12.5px] font-medium text-fg">{k}</code>
          <span className="text-[12.5px] leading-snug text-muted sm:truncate">
            {kindInfo(k).does}
            <span className="text-subtle sm:hidden"> · {tests ? `in ${tests.repo}` : 'none in this run'}</span>
          </span>
          <span className="hidden truncate text-[11.5px] text-subtle sm:block">{tests ? `in ${tests.repo}` : 'none in this run'}</span>
          <span className="tabular text-right text-[13px] font-semibold text-fg">{tests ? count(tests.runs.length) : ''}</span>
        </li>
      ))}
    </ul>
  )
}

function TestSecs({ st }: { st: StageWork }) {
  return (
    <>
      Test boxes from scratch: <span className="tabular font-semibold text-fg">{secs(st.secs)}</span> of machine time. This run re‑ran{' '}
      <span className="tabular font-semibold text-run-ink">{st.rerun ? secs(st.rerunSecs) : 'none'}</span>.
    </>
  )
}

/** The tests' share of the time saved, from the newest run that has test boxes (MEASURED). */
export function TestTime({ t, work }: { t: TestBoxes; work: WorkView }) {
  const st = work.stages.find((s) => s.id === 'tests')
  if (!st) return null
  return (
    <div className="story-card flex min-w-0 items-center gap-3 !py-2.5" style={at(1)}>
      <Round icon={<FlaskConical className="h-4.5 w-4.5" />} />
      <p className="min-w-0 flex-1 text-[12.5px] text-muted">
        <span className="font-semibold text-fg">
          Tests, {t.repo}
          {t.pr != null ? ` PR #${t.pr}` : ''}:
        </span>{' '}
        <TestSecs st={st} />
      </p>
      <BasisTag basis="measured" />
    </div>
  )
}

/** Tests are boxes too: a `testlist` box fixes which tests must pass, a `test` box runs them; new ones re-run, unchanged ones are ledger hits. */
export function TestsAsBoxes({ t, work }: { t: TestBoxes | null; work?: WorkView | null }) {
  const st = work?.stages.find((s) => s.id === 'tests') ?? null
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <div className="grid min-w-0 grid-cols-1 items-center gap-3 sm:grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)]" role="group" aria-label="A test run is two boxes">
        <div className="story-card min-w-0 !py-3" style={at(0)}>
          <p className="story-eyebrow flex items-center gap-1.5 !mb-1">
            <ListChecks className="h-3.5 w-3.5" aria-hidden /> testlist box
          </p>
          <code className="mono block truncate text-[12px] text-fg-2">&lt;test exe&gt; --list</code>
          <p className="mt-1 text-[12.5px] text-muted">fixes which tests must pass</p>
        </div>
        <ArrowRight className="story-flow-arrow mx-auto h-5 w-5 rotate-90 sm:rotate-0" aria-hidden />
        <div className="story-card min-w-0 !py-3" style={at(1)}>
          <p className="story-eyebrow flex items-center gap-1.5 !mb-1">
            <FlaskConical className="h-3.5 w-3.5" aria-hidden /> test box
          </p>
          <p className="text-[12.5px] font-medium text-fg">runs every one of them</p>
          <p className="mt-1 text-[12.5px] text-muted">output: which passed</p>
        </div>
      </div>
      <ul className="grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-[minmax(0,1fr)_1.25rem_minmax(0,1fr)]" aria-label="What happens to a test box">
        <li className="story-card flex min-w-0 items-center gap-3 !py-3" style={at(2)}>
          <Round icon={<RotateCcw className="h-4.5 w-4.5" />} tone="run" />
          <span className="min-w-0">
            <span className="block text-[13.5px] font-semibold text-fg">New or changed</span>
            <span className="block text-[12.5px] text-muted">Re‑run on our machines. Must reproduce.</span>
          </span>
        </li>
        <li className="hidden sm:block" aria-hidden />
        <li className="story-card flex min-w-0 items-center gap-3 !py-3" style={at(3)}>
          <Round icon={<Boxes className="h-4.5 w-4.5" />} tone="ok" />
          <span className="min-w-0">
            <span className="block text-[13.5px] font-semibold text-fg">Unchanged</span>
            <span className="block text-[12.5px] text-muted">From the ledger. Not re‑run.</span>
          </span>
        </li>
      </ul>
      <p className="text-[12px] text-muted">Each test box re‑runs alone (they’re heavy), against a throwaway role on the engine VM’s native PostgreSQL.</p>
      {t && (
        <div className="story-card min-w-0 !py-3" style={at(4)}>
          <div className="mb-1.5 flex min-w-0 items-center justify-between gap-3">
            <p className="story-eyebrow !mb-0 min-w-0">
              {t.repo}
              {t.pr != null ? ` PR #${t.pr}` : ''}: {count(t.runs.length)} test {t.runs.length === 1 ? 'run' : 'runs'}, {count(t.expected)} tests
            </p>
            <BasisTag basis="measured" />
          </div>
          <ul className="hidden min-w-0 flex-col gap-1 sm:flex">
            {t.runs.slice(0, 5).map((x) => (
              <li key={x.name} className="flex min-w-0 items-baseline justify-between gap-3 text-[12.5px]">
                <span className="min-w-0 truncate">
                  <code className="mono text-fg-2">{x.name}</code>
                  <span className="text-subtle">
                    {' '}
                    · {count(x.expected)} {x.expected === 1 ? 'test' : 'tests'}
                    {x.repeat > 1 ? ` ×${x.repeat}` : ''}
                  </span>
                </span>
                <span className={cn('tabular shrink-0', x.test === 't2' ? 'text-run-ink' : 'text-ok-ink')}>{x.test === 't2' ? `re‑ran${x.secs != null ? ` in ${secs(x.secs)}` : ''}` : x.test === 'ledger' ? 'ledger' : '—'}</span>
              </li>
            ))}
          </ul>
          {t.runs.length > 5 && <p className="mt-1 hidden text-[11.5px] text-subtle sm:block">and {count(t.runs.length - 5)} more</p>}
          <p className="mt-2 text-[12px] text-muted">
            {count(t.passed)}/{count(t.expected)} passed<span className="sm:hidden"> · {t.rerun ? `${count(t.rerun)} re‑ran` : ''}{t.rerun && t.ledger ? ', ' : ''}{t.ledger ? `${count(t.ledger)} from the ledger` : ''}</span>{t.listsLedger ? ` · ${t.listsLedger === t.runs.length ? 'every' : count(t.listsLedger)} test list from the ledger` : ''}.{' '}
            {st && <TestSecs st={st} />}
          </p>
          {TEST_INPUTS[t.repo] && <p className="mt-1 text-[12px] text-muted">{TEST_INPUTS[t.repo]}</p>}
        </div>
      )}
    </div>
  )
}

function InputGroup({ icon, title, i, children }: { icon: ReactNode; title: string; i: number; children: ReactNode }) {
  return (
    <div className="story-card flex min-w-0 flex-col gap-2 !py-3" style={at(i)}>
      <p className="story-eyebrow flex items-center gap-1.5 !mb-0">
        <span className="text-subtle" aria-hidden>
          {icon}
        </span>
        {title}
      </p>
      <div className="min-w-0 text-[12.5px] text-fg-2">{children}</div>
    </div>
  )
}

/** Everything that goes into one real box, in four groups. */
export function BoxInputs({ p }: { p: BoxParts }) {
  const src = p.sources.slice(0, 3)
  const deps = p.deps.slice(0, 6)
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <p className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1">
        <code className="mono text-[15px] font-semibold text-fg">{p.name.split(':').slice(0, 2).join(':')}</code>
        <span className="text-[12.5px] text-muted">{kindInfo(p.kind).does.toLowerCase()} · ledger #{count(p.idx)}</span>
      </p>
      <div className="grid min-w-0 grid-cols-1 gap-2.5 sm:grid-cols-2">
        <InputGroup i={0} icon={<FileCode2 className="h-3.5 w-3.5" />} title={`Source · ${p.sources.length + (p.layout ? 1 : 0)}`}>
          <ul className="flex flex-col gap-1">
            {src.map((s) => (
              <li key={s.path} className="flex min-w-0 items-center justify-between gap-2">
                <span className="mono truncate text-[12px]">{s.path.replace(/^backend\//, '')}</span>
                <HashChip value={s.id.slice(0, 8)} title={s.id} />
              </li>
            ))}
            {p.sources.length > src.length && <li className="text-[12px] text-subtle">+ {p.sources.length - src.length} more{p.layout ? ', and the workspace layout' : ''}</li>}
          </ul>
        </InputGroup>
        <InputGroup i={1} icon={<Boxes className="h-3.5 w-3.5" />} title={`Upstream outputs · ${p.deps.length} crates`}>
          <p className="mb-1.5 text-[12px] text-muted">Hashes of boxes it builds on</p>
          <ul className="flex flex-wrap gap-1">
            {deps.map((d) => (
              <li key={d.crate}>
                <span className="mono inline-flex items-center gap-1 rounded-[6px] bg-selected px-1.5 py-0.5 text-[11.5px]" title={d.hash}>
                  {d.crate} <span className="text-subtle">{d.hash.slice(0, 6)}</span>
                </span>
              </li>
            ))}
            {p.deps.length > deps.length && <li className="self-center text-[12px] text-subtle">+ {p.deps.length - deps.length}</li>}
          </ul>
        </InputGroup>
        <InputGroup i={2} icon={<Wrench className="h-3.5 w-3.5" />} title="Toolchain">
          <p className="mb-1.5 text-[12px] text-muted">The exact compiler image</p>
          {p.toolchain ? <HashChip value={`${p.toolchain.slice(0, 12)}…`} title={p.toolchain} /> : <span className="text-subtle">none</span>}
        </InputGroup>
        <InputGroup i={3} icon={<Terminal className="h-3.5 w-3.5" />} title="Command + settings">
          <code className="mono block truncate text-[12px]" title={[p.tool, ...p.args].join(' ')}>
            {shortCommand(p, 3)} …
          </code>
          <p className="mt-1.5 text-[12px] text-muted">
            {count(p.args.length)} flags · {count(p.env)} environment variables
          </p>
        </InputGroup>
      </div>
    </div>
  )
}

/** The four input groups fold into one hash: the box's fingerprint. */
export function BoxKey({ p }: { p: BoxParts }) {
  const parts = [
    { icon: <FileCode2 className="h-3.5 w-3.5" />, label: `${p.sources.length + (p.layout ? 1 : 0)} source hashes` },
    { icon: <Boxes className="h-3.5 w-3.5" />, label: `${p.deps.length} upstream outputs` },
    { icon: <Wrench className="h-3.5 w-3.5" />, label: 'toolchain' },
    { icon: <Terminal className="h-3.5 w-3.5" />, label: 'command + env' },
  ]
  return (
    <div className="story-keyflow">
      <ul className="flex min-w-0 flex-col gap-1.5" aria-label="Inputs">
        {parts.map((x, i) => (
          <li key={x.label} className="story-chip-in" style={at(i)}>
            <span className="text-subtle" aria-hidden>
              {x.icon}
            </span>
            {x.label}
          </li>
        ))}
      </ul>
      <div className="story-hashfn-wrap" aria-hidden>
        <ArrowRight className="story-flow-arrow h-5 w-5" />
        <span className="story-hashfn">
          <Hash className="h-5 w-5" />
        </span>
        <ArrowRight className="story-flow-arrow h-5 w-5" />
      </div>
      <div className="story-card min-w-0 border-brand/50 !py-3.5 text-center" style={at(5)}>
        <p className="story-eyebrow">Fingerprint</p>
        <HashChip value={`${p.key.slice(0, 12)}…`} tone="brand" title={p.key} />
        <p className="mt-2 text-[12px] text-muted">64 hex characters</p>
      </div>
    </div>
  )
}

/** Run the command: the files it writes are hashed into the output; fingerprint → output is one ledger line. */
export function BoxOutput({ p, t2Secs, pr }: { p: BoxParts; t2Secs: number | null; pr: number | null | undefined }) {
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <div className="grid min-w-0 grid-cols-1 items-center gap-3 sm:grid-cols-[minmax(0,0.8fr)_auto_minmax(0,1.3fr)_auto_minmax(0,0.9fr)]">
        <div className="story-card !py-3 text-center" style={at(0)}>
          <p className="story-eyebrow">Fingerprint</p>
          <HashChip value={hex12(p.key)} tone="brand" title={p.key} />
        </div>
        <ArrowRight className="story-flow-arrow mx-auto h-5 w-5 rotate-90 sm:rotate-0" aria-hidden />
        <div className="story-card !py-3" style={at(1)}>
          <p className="story-eyebrow flex items-center gap-1.5">
            <Terminal className="h-3.5 w-3.5" aria-hidden /> Run → files
          </p>
          <ul className="flex flex-col gap-1">
            {p.outputs.slice(0, 3).map((o) => (
              <li key={o.path} className="flex min-w-0 items-center justify-between gap-2">
                <span className="mono truncate text-[11.5px] text-fg-2">{o.path.replace(/-[0-9a-f]{16}\./, '.')}</span>
                <HashChip value={o.sha.slice(0, 8)} title={o.sha} />
              </li>
            ))}
            {p.summary && <li className="text-[12px] text-muted">“{p.summary}”</li>}
          </ul>
        </div>
        <ArrowRight className="story-flow-arrow mx-auto h-5 w-5 rotate-90 sm:rotate-0" aria-hidden />
        <div className="story-card !py-3 text-center" data-tone="ok" style={at(2)}>
          <p className="story-eyebrow">Output</p>
          <HashChip value={hex12(p.out)} tone="ok" title={p.out} />
        </div>
      </div>
      <p className="story-ledgerline" style={at(3)}>
        <span className="story-eyebrow !mb-0">Ledger #{count(p.idx)}</span>
        <code className="mono text-[12.5px] text-fg-2">
          {hex12(p.key)} → {hex12(p.out)}
        </code>
        {t2Secs != null && (
          <span className="text-[12.5px] text-muted">
            Re‑ran in <span className="tabular font-semibold text-fg">{secs(t2Secs)}</span> in our sandbox{pr != null ? ` for PR #${pr}` : ''}
          </span>
        )}
      </p>
    </div>
  )
}

// ================================================================= the tree

export type MerklePhase = 'pair' | 'root' | 'change' | 'signed'

/**
 * A small hash tree drawn for the idea (8 boxes): pairs combine upward into one root; in `change`,
 * one box changed and only its path lights up; in `signed`, a key signs the root.
 */
export function MerkleDemo({ phase, caption }: { phase: MerklePhase; caption?: ReactNode }) {
  const [ref, width] = useWidth<HTMLDivElement>(560)
  const leaves = phase === 'pair' ? 2 : 8
  const changedLeaf = 2
  const lv = merkleLevels(leaves, phase === 'change' ? [changedLeaf] : [])
  const narrow = width < 420
  const boxW = phase === 'pair' ? Math.min(150, width * 0.36) : Math.min(58, (width - 16) / 8 - 8)
  const boxH = phase === 'pair' ? 44 : narrow ? 26 : 30
  const rowGap = phase === 'pair' ? 74 : narrow ? 46 : 54
  const levels = lv.length
  const height = boxH + rowGap * (levels - 1) + 34
  const yOf = (level: number) => height - boxH / 2 - 2 - level * rowGap
  const span = width - 16
  const xOf = (level: number, i: number) => {
    // a node sits over the middle of the leaves it covers
    const per = 2 ** level
    const first = i * per
    const last = Math.min(leaves - 1, first + per - 1)
    const leafX = (k: number) => 8 + (span / leaves) * (k + 0.5)
    return (leafX(first) + leafX(last)) / 2
  }
  const pairNames = ['A · rustc:bingo_core', 'B · verus:bingo-core']
  const pairHashes = ['813c32fc73a1…', 'dad136790ef2…']
  const kinds = ['rustc', 'rustc', 'rustc', 'build', 'clippy', 'fmt', 'verus', 'plan']
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <div ref={ref} className="story-merkle w-full min-w-0" data-phase={phase}>
        <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img" aria-label={phase === 'pair' ? 'Two box hashes combine into one hash' : phase === 'change' ? 'One box changed; only the hashes on its path to the root changed' : 'Eight boxes hashed pairwise into one root'} className="block overflow-visible">
          {lv.slice(1).map((row) =>
            row.map((n) => {
              const kids = lv[n.level - 1].filter((c) => c.i === n.i * 2 || c.i === n.i * 2 + 1)
              return kids.map((c) => {
                const x1 = xOf(c.level, c.i)
                const y1 = yOf(c.level) - (c.level === 0 ? boxH / 2 : 7)
                const x2 = xOf(n.level, n.i)
                const y2 = yOf(n.level) + 7
                const my = (y1 + y2) / 2
                return (
                  <path
                    key={`${n.level}-${n.i}-${c.i}`}
                    pathLength={1}
                    className="story-edge"
                    data-hot={c.changed || undefined}
                    style={{ ['--l' as string]: n.level }}
                    d={`M ${x1} ${y1} C ${x1} ${my}, ${x2} ${my}, ${x2} ${y2}`}
                  />
                )
              })
            }),
          )}
          {lv.slice(1, -1).map((row) =>
            row.map((n) => (
              <circle key={`j${n.level}-${n.i}`} className="story-mjoin" data-hot={n.changed || undefined} cx={xOf(n.level, n.i)} cy={yOf(n.level)} r={7} style={{ ['--l' as string]: n.level }} />
            )),
          )}
          {lv[0].map((n) => {
            const x = xOf(0, n.i)
            const y = yOf(0)
            return (
              <g key={`l${n.i}`} className="story-mleaf" data-hot={n.changed || undefined} data-dim={phase === 'change' && !n.changed ? true : undefined} style={{ ['--i' as string]: n.i }}>
                <rect x={x - boxW / 2} y={y - boxH / 2} width={boxW} height={boxH} rx={7} />
                {phase === 'pair' ? (
                  <>
                    <text x={x} y={y - 3} textAnchor="middle">
                      {pairNames[n.i]}
                    </text>
                    <text x={x} y={y + 13} textAnchor="middle" className="story-mhash">
                      {pairHashes[n.i]}
                    </text>
                  </>
                ) : (
                  !narrow && (
                    <text x={x} y={y + 4} textAnchor="middle">
                      {kinds[n.i]}
                    </text>
                  )
                )}
              </g>
            )
          })}
          {(() => {
            const top = lv[levels - 1][0]
            const x = xOf(top.level, top.i)
            const y = yOf(top.level)
            const w = phase === 'pair' ? Math.min(200, width - 8) : Math.min(170, width - 8)
            const label = phase === 'pair' ? 'hash(A + B)' : phase === 'signed' ? 'signed root' : phase === 'change' ? 'new root' : 'root'
            return (
              <g className="story-mroot" data-hot={phase === 'change' || undefined} data-signed={phase === 'signed' || undefined}>
                <rect x={x - w / 2} y={y - 16} width={w} height={32} rx={16} />
                {phase === 'signed' && (
                  <g transform={`translate(${x - w / 2 + 8} ${y - 10})`} className="story-mkey" aria-hidden>
                    <circle cx={10} cy={10} r={10} />
                    <KeyRound x={4} y={4} width={12} height={12} strokeWidth={2.2} />
                  </g>
                )}
                <text x={x + (phase === 'signed' ? 10 : 0)} y={y + 4} textAnchor="middle">
                  {label}
                </text>
              </g>
            )
          })()}
        </svg>
      </div>
      {caption && <div className="text-[12.5px] text-muted">{caption}</div>}
    </div>
  )
}

/** The two simpler designs, one line each, and why the tree wins. */
export function WhyTree({ fullMs, nodes }: { fullMs: number | null | undefined; nodes: number | null | undefined }) {
  const rows = [
    {
      icon: <RotateCcw className="h-4.5 w-4.5" />,
      title: 'Re‑run everything',
      line: fullMs ? `Slow: ${ms(fullMs)} for all ${nodes ? count(nodes) : ''} boxes, every time.` : 'Slow: every box, every time.',
      ok: false,
    },
    { icon: <ScrollText className="h-4.5 w-4.5" />, title: 'Trust a log', line: 'Forgeable: anyone can write “passed”.', ok: false },
    { icon: <Network className="h-4.5 w-4.5" />, title: 'A Merkle tree', line: 'Check one signed root; re‑run only the new boxes.', ok: true },
  ]
  return (
    <ul className="flex min-w-0 flex-col gap-2.5" aria-label="Alternatives">
      {rows.map((r, i) => (
        <li key={r.title} className={cn('story-card flex min-w-0 items-center gap-3 !py-3', r.ok && 'border-ok/50')} style={at(i)}>
          <Round icon={r.icon} tone={r.ok ? 'ok' : undefined} />
          <span className="min-w-0 flex-1">
            <span className="block text-[13.5px] font-semibold text-fg">{r.title}</span>
            <span className="block text-[12.5px] text-muted">{r.line}</span>
          </span>
          {r.ok ? <CircleCheck className="h-5 w-5 shrink-0 text-ok" aria-label="chosen" /> : <CircleX className="h-5 w-5 shrink-0 text-subtle" aria-label="not chosen" />}
        </li>
      ))}
    </ul>
  )
}

/** The checks the server can run on any box, next to the recorded forgery it caught. */
export function TrustChecks() {
  const items = [
    { icon: <KeyRound className="h-4 w-4" />, label: 'Checks who signed it' },
    { icon: <Network className="h-4 w-4" />, label: 'Re‑hashes the tree' },
    { icon: <ShieldCheck className="h-4 w-4" />, label: 'Re‑runs any new box' },
  ]
  return (
    <ul className="flex min-w-0 flex-wrap gap-2" aria-label="What the server checks">
      {items.map((x, i) => (
        <li key={x.label} className="story-card flex items-center gap-2 !px-3 !py-2 text-[12.5px] font-medium text-fg" style={at(i)}>
          <span className="text-ok-ink" aria-hidden>
            {x.icon}
          </span>
          {x.label}
        </li>
      ))}
    </ul>
  )
}

// ================================================================= faster over time

function MiniBars({ runs, value, fmt, short, label, tone, focus, height, starts, flags }: { runs: RunPoint[]; value: (r: RunPoint) => number | null; fmt: (v: number) => string; short?: (v: number) => string; label: string; tone: 'run' | 'bar' | 'brand'; focus: number | null; height: number; starts?: Set<string | undefined>; flags?: Record<string, string> }) {
  // a flagged value (not normal) is left off the scale: its bar is clipped and hatched, its number marked †
  const max = Math.max(1, ...runs.filter((r) => !flags?.[r.id]).map((r) => value(r) ?? 0))
  return (
    <div className="story-hist-row" style={{ ['--cols' as string]: runs.length }}>
      <span className="story-hist-label">{label}</span>
      {runs.map((r, i) => {
        const v = value(r)
        const flag = v != null ? flags?.[r.id] : undefined
        return (
          <span key={r.id} className="story-hist-cell" data-dim={focus != null && focus !== i ? true : undefined} data-start={starts?.has(r.id) || undefined} title={flag}>
            <span className="tabular story-hist-val" data-flag={flag ? true : undefined}>
              {v == null ? (
                '—'
              ) : flag && short ? (
                short(v)
              ) : short ? (
                <>
                  <span className="hidden sm:inline">{fmt(v)}</span>
                  <span className="sm:hidden">{short(v)}</span>
                </>
              ) : (
                fmt(v)
              )}
              {flag && <span aria-label={`, not normal: ${flag}`}>†</span>}
            </span>
            <span className="story-hist-track" style={{ height }} aria-hidden>
              <span className="story-hist-bar" data-tone={tone} data-flag={flag ? true : undefined} style={{ height: `${v ? Math.min(100, Math.max(2, (v / max) * 100)) : 0}%`, ['--i' as string]: i }} />
            </span>
          </span>
        )
      })}
    </div>
  )
}

/** "1.2k" on a phone, where eight columns share the width. */
const kilo = (v: number) => (v >= 1000 ? `${(v / 1000).toFixed(1)}k` : count(v))

/**
 * Accepted runs: boxes re-run, T2 time, ledger size after; small multiples on shared columns. With
 * `groups`, each repo's runs sit under its name (one shared scale per row).
 */
export function RunHistory({ runs: only, groups, focus }: { runs?: RunPoint[]; groups?: RepoRuns[]; focus?: number | null }) {
  const f = focus ?? null
  const gs = groups?.length ? groups : [{ repo: '', runs: only ?? [] }]
  const runs = gs.flatMap((g) => g.runs)
  const starts = new Set(gs.slice(1).map((g) => g.runs[0]?.id))
  const slow = runs.filter((r) => SLOW_T2[r.id] && r.t2Ms != null)
  return (
    <div className="story-card min-w-0 !px-3 sm:!px-4" role="group" aria-label="Runs over time">
      {gs.length > 1 && (
        <div className="story-hist-row story-hist-repos" style={{ ['--cols' as string]: runs.length }}>
          <span className="story-hist-label">Repo</span>
          {gs.map((g) => (
            <span key={g.repo} className="story-hist-repo" style={{ gridColumn: `span ${g.runs.length}` }}>
              {repoShortName(g.repo)}
            </span>
          ))}
        </div>
      )}
      <MiniBars runs={runs} label="Boxes re‑run" value={(r) => r.frontier} fmt={count} short={kilo} tone="run" focus={f} height={84} starts={starts} />
      <MiniBars runs={runs} label="Re‑run time" value={(r) => (r.t2Ms != null ? r.t2Ms / 1000 : null)} fmt={(v) => secs(v)} short={(v) => (v >= 60 ? `${Math.floor(v / 60)}m` : `${Math.round(v)}s`)} tone="bar" focus={f} height={44} starts={starts} flags={SLOW_T2} />
      <MiniBars runs={runs} label="Ledger size" value={(r) => r.ledger} fmt={count} short={kilo} tone="brand" focus={f} height={36} starts={starts} />
      <div className="story-hist-row story-hist-names" style={{ ['--cols' as string]: runs.length }}>
        <span className="story-hist-label" />
        {runs.map((r, i) => (
          <span key={r.id} className="story-hist-cell" data-dim={f != null && f !== i ? true : undefined} data-start={starts.has(r.id) || undefined}>
            <span className="story-hist-name">{r.label}</span>
          </span>
        ))}
      </div>
      {slow.length > 0 && (
        <p className="story-hist-foot">
          † {slow.map((r) => `${r.label} ${secs(r.t2Ms! / 1000)}`).join(', ')}: {SLOW_T2_NOTE.charAt(0).toLowerCase() + SLOW_T2_NOTE.slice(1)}
        </p>
      )}
    </div>
  )
}

/** Who verified the boxes a run used: one stacked bar, then the list. */
export function Origins({ items, total, who, cross }: { items: OriginView[]; total: number; who: string; cross?: { repo: string; from: string; boxes: number; nodes: number } | null }) {
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <div className="story-card min-w-0 !py-3.5" style={at(0)}>
        <p className="story-eyebrow">
          Where {who}’s {count(total)} boxes came from
        </p>
        <div className="story-stack" aria-hidden>
          {items.map((o, i) => (
            <span key={o.label} data-n={Math.min(i, 3)} data-self={o.self || undefined} style={{ width: `${(o.boxes / Math.max(1, total)) * 100}%`, ['--i' as string]: i }} />
          ))}
        </div>
        <ul className="mt-2.5 flex flex-col gap-1">
          {items.map((o, i) => (
            <li key={o.label} className="flex min-w-0 items-baseline justify-between gap-3 text-[12.5px]">
              <span className="flex min-w-0 items-center gap-2">
                <span className="story-key story-origin-key" data-n={Math.min(i, 3)} data-self={o.self || undefined} aria-hidden />
                <span className={cn('truncate', o.self ? 'text-run-ink' : 'text-fg-2')}>{o.self ? 'Re‑ran in this run' : `Verified by ${o.label}`}</span>
              </span>
              <span className="tabular font-semibold text-fg">{count(o.boxes)}</span>
            </li>
          ))}
        </ul>
      </div>
      {cross && (
        <div className="story-card flex min-w-0 items-center gap-3 !py-3" data-tone="ok" style={at(1)}>
          <Round icon={<Boxes className="h-4.5 w-4.5" />} tone="ok" />
          <p className="min-w-0 text-[12.5px] text-muted">
            <span className="font-semibold text-fg">{cross.repo}’s first run</span> found <span className="tabular font-semibold text-fg">{count(cross.boxes)}</span> of its {count(cross.nodes)} boxes already verified by <span className="font-semibold text-fg">{cross.from}</span>.
          </p>
        </div>
      )}
    </div>
  )
}

/** A repo's first run, split into what another repo had already verified and what re-ran, and why that is safe. */
export function CrossRepo({ c }: { c: CrossReuse }) {
  const reused: [number, string][] = [
    [c.libCompiles, `compiles of ${count(c.libraries)} open‑source libraries`],
    [c.buildScripts, 'build‑script steps of those libraries'],
    [c.otherReused, 'other boxes'],
  ]
  const rerun: [number, string][] = [
    [c.own + c.checks, 'its own code: compile, lint, format, proofs'],
    [c.libsNew, `libraries ${c.from} doesn’t use`],
    [c.libsOther, `libraries ${c.from} builds with other features${c.example ? `, e.g. ${c.example}` : ''}`],
    [c.buildRerun, 'build‑script steps'],
  ]
  const list = (rows: [number, string][], tone: 'ok' | 'run') => (
    <ul className="flex min-w-0 flex-col gap-1">
      {rows
        .filter(([n]) => n > 0)
        .map(([n, what]) => (
          <li key={what} className="flex min-w-0 items-baseline gap-2 text-[12.5px]">
            <span className={cn('tabular w-9 shrink-0 text-right font-semibold', tone === 'ok' ? 'text-ok-ink' : 'text-run-ink')}>{count(n)}</span>
            <span className="min-w-0 text-fg-2">{what}</span>
          </li>
        ))}
    </ul>
  )
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <div className="story-card min-w-0 !py-3.5" style={at(0)}>
        <p className="story-eyebrow">
          {c.repo}’s first run: {count(c.nodes)} boxes
        </p>
        <div className="story-stack" role="img" aria-label={`${count(c.reused)} verified by ${c.from}, ${count(c.rerun)} re-ran`}>
          <span data-n={0} style={{ width: `${(c.reused / Math.max(1, c.nodes)) * 100}%`, ['--i' as string]: 0 }} />
          <span data-self style={{ width: `${(c.rerun / Math.max(1, c.nodes)) * 100}%`, ['--i' as string]: 1 }} />
        </div>
        <div className="mt-3 grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="min-w-0">
            <p className="mb-1.5 flex items-center gap-2 text-[13px] font-semibold text-fg">
              <span className="story-key story-origin-key" data-n={0} aria-hidden />
              {count(c.reused)} verified by {c.from}
            </p>
            {list(reused, 'ok')}
          </div>
          <div className="min-w-0">
            <p className="mb-1.5 flex items-center gap-2 text-[13px] font-semibold text-fg">
              <span className="story-key story-origin-key" data-self aria-hidden />
              {count(c.rerun)} re‑ran on our machines
            </p>
            {list(rerun, 'run')}
          </div>
        </div>
      </div>
      <div className="story-card flex min-w-0 items-center gap-3 !py-3" data-tone="ok" style={at(1)}>
        <Round icon={<Lock className="h-4.5 w-4.5" />} tone="ok" />
        <p className="min-w-0 text-[12.5px] text-muted">
          <span className="font-semibold text-fg">Only identical inputs match.</span> A repo’s own code never matches another repo’s.
        </p>
      </div>
    </div>
  )
}

// ================================================================= time saved

const GREEN_TONE: Record<Green['with']['parts'][number]['tone'], string> = { local: 'story-part-local', mbs: 'story-part-mbs', gap: 'story-part-gap' }

/** Push to a green PR, clock time, both MEASURED: the GitHub Actions Rust job with the e2e journeys vs MBS (record + verify). */
export function PushToGreen({ g }: { g: Green }) {
  const { lo, hi } = g.without
  const pct = (v: number) => `${(v / hi) * 100}%`
  const link = (href: string, text: string) => (
    <a href={href} target="_blank" rel="noreferrer" className="tabular hover:text-fg hover:underline">
      {text}
    </a>
  )
  return (
    <div className="story-card flex min-w-0 flex-col gap-3 !py-3.5" role="group" aria-label={`Push to green: ${secs(g.with.secs)} with MBS, ${secs(lo)} to ${secs(hi)} without`} style={at(0)}>
      <ul className="story-legend" aria-label="Legend">
        <li>
          <span className="story-key story-part-rr" aria-hidden />
          GitHub Actions + e2e
        </li>
        <li>
          <span className="story-key story-part-local" aria-hidden />
          Record on your machine
        </li>
        <li>
          <span className="story-key story-part-mbs" aria-hidden />
          MBS verify
        </li>
        <li className="ml-auto">
          <BasisTag basis="measured" />
        </li>
      </ul>
      <div className="story-green-row">
        <span className="story-green-who">
          Without MBS<span>GitHub Actions</span>
        </span>
        <span className="story-track story-track-tall" aria-hidden>
          <span className="story-part story-part-rr" style={{ width: pct(lo) }} />
          <span className="story-part story-part-range" style={{ width: pct(hi - lo) }} />
        </span>
        <span className="story-green-val tabular">
          {secs(lo)}
          <span className="block text-[11.5px] font-normal text-subtle">to {secs(hi)}</span>
        </span>
      </div>
      <div className="story-green-row">
        <span className="story-green-who">
          With MBS<span>push → green</span>
        </span>
        <span className="story-track story-track-tall" aria-hidden>
          {g.with.parts.map((p) => (
            <span key={p.label} className={cn('story-part', GREEN_TONE[p.tone])} style={{ width: pct(p.secs) }} title={`${p.label}: ${secs(p.secs)}`} />
          ))}
        </span>
        <span className="story-green-val tabular text-run-ink">{secs(g.with.secs)}</span>
      </div>
      <ul className="flex min-w-0 flex-col gap-1 border-t border-border pt-2.5" aria-label="With MBS, part by part">
        {g.with.parts.map((p) => (
          <li key={p.label} className="flex min-w-0 items-baseline gap-2 text-[12.5px]">
            <span className={cn('story-key shrink-0 self-center', GREEN_TONE[p.tone])} aria-hidden />
            <span className="min-w-0 flex-1 text-fg-2">
              {p.label}
              {p.note && <span className="text-subtle"> · {p.note}</span>}
            </span>
            <span className="tabular shrink-0 font-semibold text-fg">{secs(p.secs)}</span>
          </li>
        ))}
      </ul>
      <p className="text-[13px] font-semibold text-ok-ink">
        Green {secs(lo - g.with.secs)} to {secs(hi - g.with.secs)} sooner, every push like this one.
      </p>
      <ul className="story-notes">
        <li>
          Without: the Rust job’s e2e runs took {link(g.without.runs[0].url, secs(g.without.runs[0].secs))} and {link(g.without.runs[1].url, secs(g.without.runs[1].secs))}. With the mbs label it skips E2E and takes {link(g.labelled.url, secs(g.labelled.secs))}, alongside MBS.
        </li>
        <li>{g.left}</li>
      </ul>
    </div>
  )
}

/** Per stage: every box once from scratch (cold), and — in `reuse` — the part this run re-ran. */
export function StageBars({ view, mode, who }: { view: WorkView; mode: 'cold' | 'reuse'; who?: string }) {
  const max = Math.max(1, ...view.stages.map((s) => s.secs))
  return (
    <div className="story-card flex min-w-0 flex-col gap-2.5 !py-3.5" data-mode={mode}>
      <ul className="story-legend" aria-label="Legend">
        <li>
          <span className="story-key story-part-rr" aria-hidden />
          From scratch
        </li>
        {mode === 'reuse' && (
          <li>
            <span className="story-key story-part-mbs" aria-hidden />
            Re‑ran{who ? ` on ${who}` : ''}
          </li>
        )}
        <li className="ml-auto">
          <BasisTag basis="measured" />
        </li>
      </ul>
      {view.stages.map((s, i) => (
        <div key={s.id} className="story-stagerow" data-mode={mode}>
          <span className="story-stagerow-name min-w-0">
            <span className="block truncate text-[13px] font-semibold text-fg">{s.label}</span>
            <span className="block truncate text-[11.5px] text-subtle">
              {count(s.boxes)} {s.boxes === 1 ? 'box' : 'boxes'} · {s.plain}
            </span>
          </span>
          <span className="story-track" aria-hidden>
            <span className="story-part story-part-rr" style={{ width: `${(s.secs / max) * 100}%`, ['--i' as string]: i }} />
          </span>
          <span className="tabular text-right text-[12.5px] font-semibold text-fg">{secs(s.secs)}</span>
          {mode === 'reuse' && (
            <>
              <span className="story-track story-track-thin" aria-hidden>
                {s.rerunSecs > 0 && <span className="story-part story-part-mbs" style={{ width: `${(s.rerunSecs / max) * 100}%` }} />}
              </span>
              <span className="tabular text-right text-[12.5px] text-run-ink">{s.rerun ? secs(s.rerunSecs) : 'none'}</span>
            </>
          )}
        </div>
      ))}
      <div className="story-stagerow story-stagerow-total" data-mode={mode}>
        <span className="story-stagerow-name text-[13px] font-semibold text-fg">Total</span>
        <span className="truncate text-[11.5px] text-subtle">{view.partial ? `${count(view.total.timed)} of ${count(view.total.boxes)} boxes timed: at least` : `${count(view.total.boxes)} boxes`}</span>
        <span className="tabular text-right text-[14px] font-semibold text-fg">{secs(view.total.secs)}</span>
        {mode === 'reuse' && (
          <>
            <span className="truncate text-[11.5px] text-subtle">{count(view.total.rerun)} boxes re‑ran</span>
            <span className="tabular text-right text-[14px] font-semibold text-run-ink">{secs(view.total.rerunSecs)}</span>
          </>
        )}
      </div>
    </div>
  )
}

const FIG: Record<Figure['id'], { label: string; sub: string; tone: 'rr' | 'mbs' }> = {
  cold: { label: 'Without MBS', sub: 'from scratch', tone: 'rr' },
  warm: { label: 'Without MBS', sub: 'warm Roadrunner', tone: 'rr' },
  mbs: { label: 'With MBS', sub: 'this run', tone: 'mbs' },
}

/** Three machine-time figures on one scale, each with its parts and its basis. */
export function Figures({ f }: { f: ThreeFigures }) {
  const list = [f.cold, f.warm, f.mbs].filter((x): x is Figure => !!x)
  const max = Math.max(1, ...list.map((x) => x.secs))
  return (
    <div className="grid min-w-0 grid-cols-1 gap-2.5 sm:grid-cols-3">
      {list.map((x, i) => (
        <div key={x.id} className={cn('story-card flex min-w-0 flex-col gap-2 !py-3.5', x.id === 'mbs' && 'border-run/50')} style={at(i)}>
          <p className="story-eyebrow !mb-0">
            {FIG[x.id].label} · <span className="normal-case tracking-normal">{FIG[x.id].sub}</span>
          </p>
          <p className={cn('story-big', x.id === 'mbs' && 'text-run-ink')}>
            {x.floor ? '≥ ' : ''}
            {secs(x.secs)}
          </p>
          <span className="story-track" aria-hidden>
            <span className={cn('story-part', x.id === 'mbs' ? 'story-part-mbs' : 'story-part-rr')} style={{ width: `${(x.secs / max) * 100}%` }} />
          </span>
          <ul className="flex flex-col gap-0.5 text-[11.5px] text-muted">
            {x.parts.map((p) => (
              <li key={p.label} className="flex min-w-0 justify-between gap-2">
                <span className="truncate">{p.label}</span>
                <span className="tabular shrink-0">
                  {secs(p.secs)}
                  {p.basis === 'estimated' && x.parts.length > 1 ? ' *' : ''}
                </span>
              </li>
            ))}
          </ul>
          <BasisTag basis={x.basis} className="self-start" />
        </div>
      ))}
    </div>
  )
}

/** The one projection: deploy compiles avoided per week. ESTIMATED, with the formula written out. */
export function WeeklyCard({ w }: { w: Weekly }) {
  const mins = w.perWeek / 60
  return (
    <div className="story-card flex min-w-0 flex-col gap-3" style={at(0)}>
      <div className="flex min-w-0 flex-wrap items-end gap-x-4 gap-y-2">
        <p className="story-big">≈ {mins >= 10 ? Math.round(mins) : mins.toFixed(1)} min</p>
        <p className="pb-1 text-[13px] text-muted">of deploy compiles a week</p>
        <BasisTag basis="estimated" className="mb-1.5 ml-auto" />
      </div>
      <code className="mono block rounded-[8px] bg-surface-2 px-3 py-2 text-[12px] leading-relaxed text-fg-2">
        {w.formula} = {secs(w.perWeek)}
      </code>
      <ul className="story-notes">
        <li>
          {secs(w.compile)} = median compiling deploy · {secs(w.pull)} = median deploy that pulled.
        </li>
        <li>
          {w.deploys} deploys in the last {Math.round(w.days * 10) / 10} days of Roadrunner history; a busier week saves more, a quiet one less.
        </li>
      </ul>
    </div>
  )
}
