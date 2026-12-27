/**
 * LMNOP — the CI repair agent: on the schedule set here (daily by default) it reads a week of
 * Roadrunner runs, ranks the flaky / failing / slow / queue-hogging pipelines and opens fix PRs,
 * at most one per repo per UTC day. The name is a recursive backronym; every visit shows a
 * different expansion.
 */
import { Fragment, useState, type CSSProperties, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import {
  CalendarClock,
  ChevronRight,
  GitPullRequest,
  PlugZap,
  RefreshCw,
  ShieldCheck,
  Shuffle,
  Target as TargetIcon,
  TriangleAlert,
} from 'lucide-react'

import { ApiError } from '@/api/client'
import {
  useLmnopFindings,
  useLmnopPrs,
  useLmnopRun,
  useLmnopRuns,
  useLmnopSummary,
  type LmnopPr,
  type LmnopRunSummary,
  type LmnopSamplePipeline,
  type LmnopSummary,
} from '@/api/lmnop'
import { HistoryNote } from '@/components/analytics'
import { SchedulePill } from '@/components/LmnopSchedule'
import { LogViewer } from '@/components/LogViewer'
import { Markdown } from '@/components/Markdown'
import { Kicker, RepoGlyph } from '@/components/run'
import { StatusIcon } from '@/components/status'
import { Button, ExtLink, PageBody, PageHeader, Panel, Skeleton, Time } from '@/components/ui'
import { cn, formatAbsolute, formatDuration, formatPercent, formatRelative } from '@/lib/format'
import {
  CLOSE_REASONS,
  KIND_ORDER,
  blockedLabel,
  cadence,
  ciLabel,
  ciTime,
  countdown,
  dayHeading,
  groupPrsByDay,
  kindSpec,
  modelName,
  pillState,
  prState,
  runStatus,
  splitInitial,
  toTargets,
  unroll,
  whenLocal,
  type Backronym,
  type Target,
} from '@/lib/lmnop'
import { plural, usd } from '@/lib/prReviewer'
import { repoShort } from '@/lib/runs'
import { TONES } from '@/lib/status'
import { useBackronym } from '@/lib/useBackronym'
import { useNow } from '@/lib/useNow'

const RULE_TEXT =
  'At most one new LMNOP PR per repository per UTC day, and never a second while one is still open. LMNOP closes its own PR when it conflicts, stays red for a day or sits open for 3 days. A repo it reviewed without a PR, or whose PR it closed, waits out a cooldown unless its default branch goes red again.'

export function LmnopPage() {
  const summary = useLmnopSummary()
  // Relative times only; the countdown keeps its own one-second clock.
  const now = useNow(30_000)
  const s = summary.data
  // Never run: one calm "first run" card instead of two empty lists.
  const neverRun = !!s && !s.last_run && s.totals.runs === 0
  // Backend not deployed: the hero says so once; the rest would only repeat it.
  const missing = !s && summary.isError && isMissing(summary.error)
  return (
    <>
      <PageHeader
        title="LMNOP"
        subtitle="The CI repair agent"
        actions={s ? <SchedulePill s={s} /> : undefined}
      />
      <PageBody className="page-in space-y-5">
        <Hero summary={summary} now={now} />
        {s && !s.github_app.configured && <AppNotice />}
        {s && <ProblemsNotice problems={s.problems} />}
        {missing ? (
          <HowItWorks className="max-w-[820px]" />
        ) : (
          <>
            <Targets windowDays={s?.window_days ?? 7} />
            <div className="grid min-w-0 items-start gap-5 xl:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
              {neverRun ? <FirstRun s={s} now={now} /> : <PrLedger s={s} now={now} />}
              <div className="min-w-0 space-y-5">
                {!neverRun && <RunHistory s={s} now={now} />}
                <HowItWorks s={s} />
              </div>
            </div>
          </>
        )}
        {!missing && (
          <HistoryNote>
            Targets come from the live analyzer over Roadrunner's run history (no model involved); PRs and runs are what
            LMNOP recorded. Days are UTC days, the unit of the one-PR-per-repo rule.
          </HistoryNote>
        )}
      </PageBody>
    </>
  )
}

// ----------------------------------------------------------------- errors

/** The routes aren't there yet (backend not deployed): calm, not a warning. */
function isMissing(err: unknown): boolean {
  return err instanceof ApiError && err.status === 404
}

function errorDetail(err: unknown): string {
  if (err instanceof ApiError) {
    const msg = err.message && err.message !== 'API error' ? `: ${err.message}` : ''
    return `The LMNOP API answered ${err.status}${msg}.`
  }
  return err instanceof Error ? `${err.message}.` : 'Network error.'
}

/** One calm line inside a panel: what's missing, why, and a retry when retrying can help. */
function SectionNotice({ error, what, onRetry }: { error: unknown; what: string; onRetry?: () => void }) {
  const missing = isMissing(error)
  const Icon = missing ? PlugZap : TriangleAlert
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 px-4 py-3.5 text-[13px]">
      <Icon className={cn('h-4 w-4 shrink-0', missing ? 'text-subtle' : 'text-warn')} aria-hidden />
      <p className="min-w-0 flex-1 text-muted">
        {missing ? (
          <>{what} will show here once the LMNOP API is deployed.</>
        ) : (
          <>
            <span className="font-medium text-fg">Couldn't load {what.toLowerCase()}.</span> {errorDetail(error)}
          </>
        )}
      </p>
      {onRetry && !missing && (
        <Button variant="ghost" onClick={onRetry} className="-my-1 shrink-0">
          <RefreshCw className="h-3.5 w-3.5" aria-hidden />
          Retry
        </Button>
      )}
    </div>
  )
}

/** The hero's status band when /summary fails: the page still explains itself above it. */
function HeroNotice({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  const missing = isMissing(error)
  const Icon = missing ? PlugZap : TriangleAlert
  return (
    <div className="flex min-w-0 items-start gap-3 border-t border-border px-5 py-4 sm:px-6 lg:px-8">
      <span
        className={cn(
          'flex h-8 w-8 shrink-0 items-center justify-center rounded-lg',
          missing ? 'bg-selected text-muted' : 'bg-warn-soft text-warn-ink',
        )}
      >
        <Icon className="h-4 w-4" aria-hidden />
      </span>
      <div className="min-w-0 flex-1 text-[13px]">
        <div className="font-medium text-fg">{missing ? "LMNOP's API isn't deployed yet" : "Couldn't load LMNOP's status"}</div>
        <p className="mt-0.5 break-words text-muted">
          {missing
            ? 'This page fills in as soon as the backend ships; until then, here is what LMNOP will do.'
            : errorDetail(error)}
        </p>
      </div>
      {!missing && (
        <Button onClick={onRetry} className="shrink-0">
          <RefreshCw className="h-3.5 w-3.5" aria-hidden />
          Retry
        </Button>
      )}
    </div>
  )
}

function AppNotice() {
  return (
    <div className="flex min-w-0 items-start gap-3 rounded-[10px] border border-border bg-surface px-4 py-3 shadow-card">
      <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-selected text-muted">
        <PlugZap className="h-3.5 w-3.5" aria-hidden />
      </span>
      <p className="min-w-0 text-[13px] text-muted">
        <span className="font-medium text-fg">The LMNOP GitHub App isn't connected.</span> LMNOP still ranks pipelines
        below, but it can't open PRs until <Code>LMNOP_APP_ID</Code> and <Code>LMNOP_APP_KEY_B64</Code> are set.
      </p>
    </div>
  )
}

/** Other degradations the backend reports (the GitHub App one has its own notice). */
function ProblemsNotice({ problems }: { problems?: string[] }) {
  const rest = (problems ?? []).filter((p) => !/github app/i.test(p))
  if (!rest.length) return null
  return (
    <div className="flex min-w-0 items-start gap-3 rounded-[10px] border border-warn/40 bg-warn-soft px-4 py-3 text-[13px] text-warn-ink">
      <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
      <ul className="min-w-0 space-y-0.5 break-words">
        {rest.map((p) => (
          <li key={p}>{p[0].toUpperCase() + p.slice(1)}.</li>
        ))}
      </ul>
    </div>
  )
}

function Code({ children }: { children: ReactNode }) {
  return <code className="mono rounded bg-selected px-1 py-px text-[12px] whitespace-nowrap text-fg">{children}</code>
}

// ----------------------------------------------------------------- hero

type SummaryQuery = ReturnType<typeof useLmnopSummary>

function Hero({ summary, now }: { summary: SummaryQuery; now: number }) {
  const { index, backronym, total, reroll } = useBackronym()
  const s = summary.data
  return (
    <section aria-label="LMNOP" className="min-w-0 overflow-hidden rounded-[12px] border border-border bg-surface shadow-card">
      <div className="px-5 pt-4 pb-6 sm:px-6 lg:px-8 lg:pt-6 lg:pb-8">
        <div className="flex min-w-0 items-center justify-between gap-3">
          <Kicker>
            Recursive backronym <span className="tabular">· {String(index + 1).padStart(2, '0')} of {total}</span>
          </Kicker>
          <Button variant="ghost" onClick={reroll} title="Show another expansion" className="-mr-2">
            <Shuffle className="h-3.5 w-3.5" aria-hidden />
            Another
          </Button>
        </div>
        <h2 className="mt-2 sm:mt-3">
          <button
            type="button"
            onClick={reroll}
            title="Show another expansion"
            // Letters are split into spans for the unfold; give assistive tech the plain sentence.
            aria-label={`${backronym.text}. Show another expansion`}
            className="group/bk -mx-1 block max-w-full rounded-md px-1 text-left focus-visible:outline-offset-4"
          >
            {/* key: a new expansion remounts and replays the unfold */}
            <BackronymLine key={index} b={backronym} />
          </button>
        </h2>
        <p
          key={`echo-${index}`}
          className="lmnop-echo mono mt-2.5 overflow-hidden text-[11.5px] leading-4 whitespace-nowrap text-subtle"
          title="Recursive: the L in LMNOP stands for LMNOP"
          aria-hidden
        >
          <Echo b={backronym} />
        </p>
        <p className="mt-4 max-w-[68ch] text-[13.5px] leading-5 text-pretty text-muted">{oneLiner(s)}</p>
      </div>
      {s ? (
        <StatusStrip s={s} now={now} />
      ) : summary.isError ? (
        <HeroNotice error={summary.error} onRetry={() => void summary.refetch()} />
      ) : (
        <StripSkeleton />
      )}
    </section>
  )
}

function oneLiner(s?: LmnopSummary): string {
  const when = cadence(s)
  const days = s?.window_days ?? 7
  const window = days === 7 ? 'a week' : `${days} days`
  return `${when} it reads ${window} of Roadrunner runs, finds the flaky, failing, slow and queue-hogging pipelines, and opens pull requests that fix them.`
}

/** The recursion unrolled: "((((LMNOP …) …) …) …", the self-reference a shade darker, fading out. */
function Echo({ b }: { b: Backronym }) {
  const depth = 4
  const text = unroll(b, depth)
  const head = '('.repeat(depth) + 'LMNOP'
  return (
    <>
      <span className="text-muted">{head}</span>
      {text.slice(head.length)}
    </>
  )
}

/** "LMNOP Mends Nightly Obstinate Pipelines": initials set first, each word unfolds out of its letter. */
function BackronymLine({ b }: { b: Backronym }) {
  return (
    <span className="block text-[29px] leading-[1.12] font-semibold tracking-[-0.03em] text-balance sm:text-[36px] lg:text-[42px] xl:text-[48px]">
      {b.words.map((w, i) => {
        const [initial, rest] = splitInitial(w)
        const style = { '--i': i } as CSSProperties
        return (
          <Fragment key={i}>
            {i > 0 && ' '}
            <span className="whitespace-nowrap">
              <span className="lmnop-initial text-fg" style={style}>
                {initial}
              </span>
              <span
                className={cn(
                  'lmnop-rest transition-colors duration-150',
                  i === 0 ? 'text-fg' : 'text-muted group-hover/bk:text-fg-2',
                )}
                style={style}
              >
                {rest}
              </span>
            </span>
          </Fragment>
        )
      })}
      {b.tail && (
        <>
          {' '}
          <span
            className="lmnop-rest font-medium text-subtle transition-colors duration-150 group-hover/bk:text-muted"
            style={{ '--i': b.words.length } as CSSProperties}
          >
            {b.tail}
          </span>
        </>
      )}
    </span>
  )
}

// ----------------------------------------------------------------- status strip

function Cell({ label, children, className }: { label: ReactNode; children: ReactNode; className?: string }) {
  return (
    <div className={cn('min-w-0 border-t border-l border-border px-5 py-4 sm:px-6 lg:px-8', className)}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-muted">{label}</div>
      {children}
    </div>
  )
}

const VALUE = 'tabular mt-1 text-[22px] leading-7 font-semibold tracking-[-0.02em] text-fg'
const HINT = 'mt-1 text-[12px] leading-4 text-pretty text-subtle'

function StatusStrip({ s, now }: { s: LmnopSummary; now: number }) {
  const last = s.last_run
  const running = last?.status === 'running'
  const today = s.today
  return (
    <div className="border-t border-border">
      <dl className="-mt-px -ml-px grid grid-cols-1 min-[440px]:grid-cols-2 xl:grid-cols-[1fr_1fr_1.3fr_1fr]">
        <Cell label={<dt>Next run</dt>}>
          <dd>
            {s.switched_off ? (
              <>
                <div className={cn(VALUE, 'text-warn-ink')}>Switched off</div>
                <div className={HINT}>LMNOP_ENABLED is false: nothing runs; targets below stay live.</div>
              </>
            ) : running ? (
              <>
                <div className={cn(VALUE, 'flex items-center gap-2 text-run-ink')}>
                  <StatusIcon status="running" className="h-[18px] w-[18px]" />
                  Running now
                </div>
                <div className={HINT}>started {formatRelative(last.started_at, now)}</div>
              </>
            ) : s.run_requested_at ? (
              <>
                <Countdown iso={s.next_run_at} />
                <div className={HINT} title={s.next_run_at ? formatAbsolute(s.next_run_at) : undefined}>
                  Run now{s.run_requested_by ? ` by ${s.run_requested_by.split('@')[0]}` : ''} · starts at the next check
                </div>
              </>
            ) : !s.enabled || !s.next_run_at ? (
              <>
                <div className={cn(VALUE, 'text-warn-ink')}>Paused</div>
                <div className={HINT}>Runs only when started with Run now; targets below stay live.</div>
              </>
            ) : (
              <>
                <Countdown iso={s.next_run_at} />
                <div className={HINT} title={formatAbsolute(s.next_run_at)}>
                  {whenLocal(s.next_run_at, now)} your time
                </div>
              </>
            )}
          </dd>
        </Cell>
        <Cell label={<dt>Last run</dt>}>
          <dd>
            {last && !running ? (
              <>
                <RunStatusValue status={last.status} />
                <div className={HINT}>
                  <Time iso={last.finished_at ?? last.started_at} now={now} /> · {plural(last.prs_opened, 'PR')} from{' '}
                  {plural(last.candidates, 'candidate')}
                </div>
              </>
            ) : last && running ? (
              <>
                <div className={VALUE}>{plural(last.prs_opened, 'PR')}</div>
                <div className={HINT}>so far, of {plural(last.candidates, 'candidate')}</div>
              </>
            ) : (
              <>
                <div className={cn(VALUE, 'text-muted')}>Not yet</div>
                <div className={HINT}>{s.next_run_at ? `First run ${whenLocal(s.next_run_at, now)}` : 'No run scheduled'}</div>
              </>
            )}
          </dd>
        </Cell>
        <Cell
          label={
            <>
              <dt>Today</dt>
              <span className="tabular text-subtle">{shortUtc(today.date)} UTC</span>
              <RuleBadge className="ml-auto" />
            </>
          }
        >
          <dd>
            <div className={VALUE}>
              {today.prs_opened}
              <span className="ml-1.5 text-[13px] font-medium tracking-normal text-muted">
                {today.prs_opened === 1 ? 'PR opened' : 'PRs opened'}
              </span>
            </div>
            <div className={cn(HINT, 'truncate')} title={today.repos_with_pr_today.join(', ')}>
              {today.repos_with_pr_today.length
                ? today.repos_with_pr_today.map(repoShort).join(', ')
                : 'None yet today'}
            </div>
          </dd>
        </Cell>
        <Cell label={<dt>So far</dt>}>
          <dd>
            <div className={VALUE}>
              {s.totals.prs_merged}
              <span className="ml-1.5 text-[13px] font-medium tracking-normal text-muted">
                merged of {s.totals.prs_opened}
              </span>
            </div>
            <div className={HINT}>
              {plural(s.totals.repos_touched, 'repo')} · {plural(s.totals.runs, 'run')}
              {s.totals.prs_closed_stuck ? <> · {s.totals.prs_closed_stuck} closed as stuck</> : null}
            </div>
          </dd>
        </Cell>
      </dl>
    </div>
  )
}

function shortUtc(day: string): string {
  const d = new Date(`${day}T12:00:00Z`)
  return Number.isNaN(d.getTime()) ? day : d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' })
}

/** The one-PR-per-repo-per-day rule, as a quiet badge. */
function RuleBadge({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        'inline-flex h-5 items-center gap-1 rounded-full border border-border px-2 text-[11px] font-medium whitespace-nowrap text-muted',
        className,
      )}
      title={RULE_TEXT}
    >
      1 PR per repo per day
    </span>
  )
}

/** Ticks every second on its own so the rest of the page doesn't. */
function Countdown({ iso }: { iso: string | null }) {
  const now = useNow(1000)
  const left = countdown(iso, now)
  return (
    <div className={VALUE} title={iso ? formatAbsolute(iso) : undefined}>
      {left === 'due now' || left === '—' ? left : <>in {left}</>}
    </div>
  )
}

function RunStatusValue({ status }: { status: string }) {
  const r = runStatus(status)
  const t = TONES[r.tone]
  const Icon = t.icon
  return (
    <div className={cn(VALUE, 'flex items-center gap-2', r.tone === 'ok' ? 'text-fg' : t.ink)}>
      <Icon className={cn('h-[18px] w-[18px] shrink-0', t.mark, t.spin && 'spin')} strokeWidth={2} aria-hidden />
      {r.label}
    </div>
  )
}

function StripSkeleton() {
  return (
    <div className="grid grid-cols-1 gap-px border-t border-border min-[440px]:grid-cols-2 xl:grid-cols-[1fr_1fr_1.3fr_1fr]" aria-busy="true">
      {[0, 1, 2, 3].map((i) => (
        <div key={i} className="px-5 py-4 sm:px-6 lg:px-8">
          <Skeleton className="h-3 w-16" />
          <Skeleton className="mt-2.5 h-6 w-28" />
          <Skeleton className="mt-2 h-3 w-36" />
        </div>
      ))}
    </div>
  )
}

// ----------------------------------------------------------------- targets

/** rank · target · fail rate · flakes · p95 (+queue) · CI time · score · today */
const TARGET_GRID =
  'xl:grid-cols-[20px_minmax(0,1fr)_64px_52px_88px_64px_60px_124px] xl:gap-x-4'

function KindChip({ kind, className }: { kind: string; className?: string }) {
  const k = kindSpec(kind)
  const Icon = k.icon
  return (
    <span
      className={cn('inline-flex h-5 shrink-0 items-center gap-1 rounded-[5px] pr-1.5 pl-1 text-[11px] font-medium whitespace-nowrap', k.chip, className)}
      title={k.long}
    >
      <Icon className="h-3 w-3 shrink-0" strokeWidth={2} aria-hidden />
      {k.label}
    </span>
  )
}

function Targets({ windowDays }: { windowDays: number }) {
  const q = useLmnopFindings(windowDays)
  const now = useNow(30_000)
  const findings = q.data?.findings ?? []
  const targets = toTargets(findings)
  const eligible = targets.filter((t) => t.eligible)
  const handled = targets.filter((t) => !t.eligible)
  const counts = KIND_ORDER.map((k) => [k, findings.filter((f) => f.kind === k).length] as const).filter(([, n]) => n > 0)
  return (
    <Panel
      title="Today's targets"
      aside={
        q.data ? (
          <>
            {counts.length > 0 && (
              <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
                {counts.map(([k, n]) => {
                  const spec = kindSpec(k)
                  const Icon = spec.icon
                  return (
                    <span key={k} className="inline-flex items-center gap-1 whitespace-nowrap" title={spec.long}>
                      <Icon className={cn('h-3.5 w-3.5', spec.mark)} strokeWidth={2} aria-hidden />
                      <span className="tabular text-fg-2">{n}</span> {spec.label.toLowerCase()}
                    </span>
                  )
                })}
              </span>
            )}
            <span className="tabular whitespace-nowrap text-subtle">
              {q.data.window_days}-day window
              {q.data.generated_at ? ` · ${formatRelative(q.data.generated_at, now)}` : ''}
            </span>
          </>
        ) : undefined
      }
    >
      {!q.data ? (
        q.isError ? (
          <SectionNotice error={q.error} what="Targets" onRetry={() => void q.refetch()} />
        ) : (
          <TargetsSkeleton />
        )
      ) : !targets.length && q.data.problem ? (
        <div className="flex min-w-0 items-start gap-3 px-4 py-4 text-[13px]">
          <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0 text-warn" aria-hidden />
          <p className="min-w-0 break-words text-muted">
            <span className="font-medium text-fg">The analyzer couldn't read Roadrunner history.</span> {q.data.problem}
          </p>
        </div>
      ) : !targets.length ? (
        <div className="flex min-w-0 items-start gap-3 px-4 py-5 text-[13px]">
          <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-ok" aria-hidden />
          <p className="text-muted">
            <span className="font-medium text-fg">Nothing to fix.</span> No pipeline crossed LMNOP's thresholds in the last{' '}
            {q.data.window_days} days.
          </p>
        </div>
      ) : (
        <div className={cn('min-w-0 transition-opacity', q.isPlaceholderData && 'opacity-60')}>
          <div className={cn('hidden border-b border-border px-4 py-2 text-[12px] text-muted xl:grid', TARGET_GRID)} aria-hidden>
            <span className="text-right">#</span>
            <span>Repository</span>
            <span className="text-right">Fail rate</span>
            <span className="text-right">Flakes</span>
            <span className="text-right">p95 run</span>
            <span className="text-right">CI time</span>
            <span>Score</span>
            <span>Today</span>
          </div>
          {eligible.length > 0 ? (
            <ol aria-label="Eligible for a PR today" className="divide-y divide-row">
              {eligible.map((t, i) => (
                <TargetRow key={t.repo} t={t} rank={i + 1} style={{ '--i': Math.min(i, 8) } as CSSProperties} />
              ))}
            </ol>
          ) : (
            <p className="px-4 py-3 text-[13px] text-muted">Every repo below already has its LMNOP PR. Nothing left for today.</p>
          )}
          {handled.length > 0 && (
            <>
              <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 border-y border-border bg-surface-2 px-4 py-2 text-[12px] text-muted">
                <span className="font-medium text-fg-2">Already handled</span>
                <span className="tabular">{plural(handled.length, 'repo')}</span>
                <span className="hidden text-subtle sm:inline">· one LMNOP PR per repo per day, and never two open at once</span>
              </div>
              <ul aria-label="Not eligible today" className="divide-y divide-row">
                {handled.map((t) => (
                  <TargetRow key={t.repo} t={t} />
                ))}
              </ul>
            </>
          )}
        </div>
      )}
    </Panel>
  )
}

function emphasised(t: Target): Set<string> {
  return new Set(t.findings.map((f) => kindSpec(f.kind).metric))
}

function Metric({ on, children, className }: { on: boolean; children: ReactNode; className?: string }) {
  return <span className={cn('tabular', on ? 'font-medium text-fg' : 'text-muted', className)}>{children}</span>
}

function TargetRow({ t, rank, style }: { t: Target; rank?: number; style?: CSSProperties }) {
  const m = t.metrics
  const em = emphasised(t)
  const samples = t.findings.flatMap((f) => f.sample_pipelines)
  const seen = new Set<number>()
  const uniq = samples.filter((p) => (seen.has(p.number) ? false : (seen.add(p.number), true))).slice(0, 4)
  const [owner] = t.repo.split('/')
  const repoId = t.findings.find((f) => f.repo_id != null)?.repo_id ?? null
  const tests = (m.top_failing_tests ?? []).slice(0, 2)
  return (
    <li
      className={cn('rise-in grid min-w-0 grid-cols-[20px_minmax(0,1fr)] items-start gap-x-3 px-4 py-3', TARGET_GRID)}
      style={style}
    >
      <span className="mono tabular pt-[3px] text-right text-[12px] text-subtle">{rank ?? ''}</span>
      <div className="min-w-0">
        <div className="flex min-w-0 items-center gap-2">
          <RepoGlyph repo={t.repo} />
          {repoId != null ? (
            <Link
              to={`/repos/${repoId}`}
              className={cn('min-w-0 truncate text-[13px] font-medium underline-offset-2 hover:underline', t.eligible ? 'text-fg' : 'text-fg-2')}
              title={`${t.repo}: open its Roadrunner history`}
            >
              {repoShort(t.repo)}
            </Link>
          ) : (
            <span className={cn('min-w-0 truncate text-[13px] font-medium', t.eligible ? 'text-fg' : 'text-fg-2')} title={t.repo}>
              {repoShort(t.repo)}
            </span>
          )}
          <span className="hidden min-w-0 shrink-[8] truncate text-[12px] text-subtle sm:inline">{owner}</span>
          <Eligibility t={t} className="ml-auto xl:hidden" />
        </div>
        <ul className="mt-1.5 space-y-1">
          {t.findings.map((f) => (
            <li key={f.kind} className="flex min-w-0 items-start gap-2">
              <KindChip kind={f.kind} className="mt-px" />
              <span className="min-w-0 text-[12.5px] leading-[1.45] text-pretty text-fg-2">{f.headline}</span>
            </li>
          ))}
        </ul>
        {/* below xl the numbers ride along in one wrapping line */}
        <div className="mt-1.5 flex min-w-0 flex-wrap items-center gap-x-3 gap-y-0.5 text-[12px] xl:hidden">
          <Metric on={em.has('fail_rate')}>{formatPercent(m.fail_rate)} fail</Metric>
          {m.flake_count != null && <Metric on={em.has('flake_count')}>{plural(m.flake_count, 'flake')}</Metric>}
          <Metric on={em.has('p95_duration_s')}>p95 {formatDuration(m.p95_duration_s)}</Metric>
          {m.queue_wait_p95_s != null && <Metric on={em.has('queue_wait_p95_s')}>queue p95 {formatDuration(m.queue_wait_p95_s)}</Metric>}
          <Metric on={false}>{ciTime(m.ci_minutes)} CI</Metric>
          <Metric on={false}>score {Math.round(t.score)}</Metric>
        </div>
        <div className="mt-1.5 flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-[11.5px] text-subtle">
          <span className="tabular">{plural(m.runs, 'run')}</span>
          {m.worst_step && (
            <span className="min-w-0 truncate">
              worst step <span className="mono text-[11px] text-muted">{m.worst_step}</span>
            </span>
          )}
          {tests.length > 0 && (
            <span className="min-w-0 truncate" title={(m.top_failing_tests ?? []).join('\n')}>
              top failing <span className="mono text-[11px] text-muted">{tests.join(', ')}</span>
            </span>
          )}
          {uniq.length > 0 && (
            <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5" aria-label="Sample pipelines">
              {uniq.map((p) => (
                <SampleLink key={p.number} p={p} />
              ))}
            </span>
          )}
        </div>
      </div>
      <span className="hidden pt-[2px] text-right text-[13px] xl:block">
        <Metric on={em.has('fail_rate')}>{formatPercent(m.fail_rate)}</Metric>
      </span>
      <span className="hidden pt-[2px] text-right text-[13px] xl:block">
        <Metric on={em.has('flake_count')}>{m.flake_count ?? '—'}</Metric>
      </span>
      <span className="hidden pt-[2px] text-right text-[13px] xl:block">
        <Metric on={em.has('p95_duration_s')}>{formatDuration(m.p95_duration_s)}</Metric>
        {m.queue_wait_p95_s != null && (
          <span className="block text-[11.5px]" title="Queue wait, p95">
            <Metric on={em.has('queue_wait_p95_s')} className={em.has('queue_wait_p95_s') ? '' : 'text-subtle'}>
              queue {formatDuration(m.queue_wait_p95_s)}
            </Metric>
          </span>
        )}
      </span>
      <span className="hidden pt-[2px] text-right text-[13px] xl:block">
        <Metric on={false}>{ciTime(m.ci_minutes)}</Metric>
      </span>
      <ScoreBar score={t.score} className="hidden pt-[2px] xl:block" />
      <span className="hidden pt-[3px] xl:block">
        <Eligibility t={t} />
      </span>
    </li>
  )
}

/** The ranking score on a fixed 0–100 scale: number plus a thin bar from zero. */
function ScoreBar({ score, className }: { score: number; className?: string }) {
  const v = Math.max(0, Math.min(100, score))
  return (
    <span className={cn('min-w-0', className)}>
      <span className="tabular block text-[13px] text-fg-2">{Math.round(v)}</span>
      <span className="mt-1 block h-1 w-full overflow-hidden rounded-full bg-track" role="meter" aria-label="Score" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(v)}>
        <span className="block h-full rounded-full bg-bar" style={{ width: `${Math.max(v, 2)}%` }} />
      </span>
    </span>
  )
}

function Eligibility({ t, className }: { t: Target; className?: string }) {
  if (t.eligible) {
    return (
      <span className={cn('inline-flex shrink-0 items-center gap-1.5 text-[12px] font-medium whitespace-nowrap text-fg', className)} title="LMNOP may open a PR here at the next run">
        <TargetIcon className="h-3.5 w-3.5 shrink-0 text-fg-2" aria-hidden />
        Eligible
      </span>
    )
  }
  return (
    <span className={cn('inline-flex shrink-0 items-center gap-1.5 text-[12px] whitespace-nowrap text-muted', className)} title={RULE_TEXT}>
      <GitPullRequest className="h-3.5 w-3.5 shrink-0 text-subtle" aria-hidden />
      {blockedLabel(t.blocked)}
    </span>
  )
}

function SampleLink({ p }: { p: LmnopSamplePipeline }) {
  const body = (
    <>
      <StatusIcon status={p.status} className="h-3 w-3" />
      <span className="tabular">#{p.number}</span>
    </>
  )
  if (!p.url) return <span className="inline-flex items-center gap-1 text-muted">{body}</span>
  return (
    <a
      href={p.url}
      target="_blank"
      rel="noreferrer"
      className="inline-flex items-center gap-1 rounded text-muted underline-offset-2 transition-colors hover:text-fg hover:underline"
      title={`Pipeline #${p.number} (${p.status}) on Roadrunner`}
    >
      {body}
    </a>
  )
}

function TargetsSkeleton() {
  return (
    <div className="divide-y divide-row" aria-busy="true">
      {[0, 1, 2, 3].map((i) => (
        <div key={i} className="flex items-start gap-3 px-4 py-3.5">
          <Skeleton className="h-5 w-5 rounded-[5px]" />
          <div className="min-w-0 flex-1 space-y-2">
            <Skeleton className="h-3.5 w-40" />
            <Skeleton className="h-3 w-[min(32rem,90%)]" />
          </div>
          <Skeleton className="hidden h-3.5 w-24 sm:block" />
        </div>
      ))}
    </div>
  )
}

// ----------------------------------------------------------------- first run

function FirstRun({ s, now }: { s: LmnopSummary; now: number }) {
  const steps = [
    'Ranks the targets above from the last week of Roadrunner runs.',
    'Works the eligible repos a few at a time and opens at most one fix PR in each.',
    'Writes a summary of what it fixed and what it left alone.',
  ]
  return (
    <section
      aria-label="First run"
      className="min-w-0 rounded-[10px] border border-dashed border-border-strong px-5 py-6 sm:px-6"
    >
      <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-selected text-muted">
        <CalendarClock className="h-4 w-4" aria-hidden />
      </span>
      <h2 className="mt-3 text-[15px] font-semibold tracking-[-0.01em] text-fg">LMNOP hasn't run yet</h2>
      <p className="mt-1 text-[13px] text-pretty text-muted">
        {s.next_run_at ? (
          <>
            First run{' '}
            <span className="text-fg-2" title={formatAbsolute(s.next_run_at)}>
              {whenLocal(s.next_run_at, now)} your time
            </span>
            , in {countdown(s.next_run_at, now).replace(/ \d+s$/, '')}. Its pull requests and run summaries appear here.
          </>
        ) : (
          'No run is scheduled. Its pull requests and run summaries appear here after the first one.'
        )}
      </p>
      <ol className="mt-4 space-y-2">
        {steps.map((t, i) => (
          <li key={i} className="flex min-w-0 items-baseline gap-2.5 text-[13px] text-fg-2">
            <span className="mono tabular w-3 shrink-0 text-[11.5px] text-subtle">{i + 1}</span>
            <span className="min-w-0">{t}</span>
          </li>
        ))}
      </ol>
    </section>
  )
}

// ----------------------------------------------------------------- PR ledger

const LEDGER_DAYS = 7

function NotRunYet({ s, now, what }: { s?: LmnopSummary; now: number; what: string }) {
  return (
    <div className="px-4 py-6 text-[13px] text-muted">
      <span className="font-medium text-fg">LMNOP hasn't run yet.</span>{' '}
      {s?.next_run_at ? (
        <>
          First run{' '}
          <span className="text-fg-2" title={formatAbsolute(s.next_run_at)}>
            {whenLocal(s.next_run_at, now)}
          </span>{' '}
          (in {countdown(s.next_run_at, now).replace(/ \d+s$/, '')}); {what} show up here after it.
        </>
      ) : (
        <>{what[0].toUpperCase() + what.slice(1)} show up here after the first run.</>
      )}
    </div>
  )
}

function PrLedger({ s, now }: { s?: LmnopSummary; now: number }) {
  const q = useLmnopPrs(100)
  const [all, setAll] = useState(false)
  const prs = q.data?.prs ?? []
  const days = groupPrsByDay(prs)
  const shown = all ? days : days.slice(0, LEDGER_DAYS)
  const open = prs.filter((p) => p.state === 'open').length
  const merged = prs.filter((p) => p.state === 'merged').length
  return (
    <Panel
      title="Pull requests"
      aside={
        prs.length ? (
          <span className="tabular">
            {open} open · {merged} merged
          </span>
        ) : undefined
      }
    >
      {!q.data ? (
        q.isError ? (
          <SectionNotice error={q.error} what="Pull requests" onRetry={() => void q.refetch()} />
        ) : (
          <ListSkeleton rows={5} />
        )
      ) : !prs.length ? (
        s && !s.last_run ? (
          <NotRunYet s={s} now={now} what="its PRs" />
        ) : (
          <p className="px-4 py-6 text-[13px] text-muted">No LMNOP pull requests yet.</p>
        )
      ) : (
        <>
          {shown.map((d) => (
            <section key={d.day} aria-label={dayHeading(d.day, now)} className="border-b border-row last:border-0">
              <h3 className="flex min-w-0 items-baseline justify-between gap-3 px-4 pt-3 pb-1 text-[12px]">
                <span className="min-w-0 truncate">
                  <span className="font-medium text-fg-2">{dayHeading(d.day, now)}</span>
                  {dayHeading(d.day, now).length < 10 && <span className="tabular ml-1.5 text-subtle">{shortUtc(d.day)}</span>}
                </span>
                <span className="tabular shrink-0 text-subtle">{plural(d.prs.length, 'repo')}</span>
              </h3>
              <ul className="pb-1.5">
                {d.prs.map((p) => (
                  <PrRow key={`${p.repo}#${p.number ?? p.opened_at}`} p={p} now={now} />
                ))}
              </ul>
            </section>
          ))}
          {days.length > LEDGER_DAYS && (
            <div className="border-t border-border px-4 py-2.5">
              <Button variant="ghost" onClick={() => setAll((v) => !v)}>
                {all ? `Show the last ${LEDGER_DAYS} days` : `Show all ${days.length} days`}
              </Button>
            </div>
          )}
        </>
      )}
    </Panel>
  )
}

function PrRow({ p, now }: { p: LmnopPr; now: number }) {
  const st = prState(p.state)
  const why = p.state === 'closed' && p.close_reason ? CLOSE_REASONS[p.close_reason] : undefined
  const t = TONES[st.tone]
  const Icon = st.icon
  return (
    <li className="grid min-w-0 grid-cols-[16px_minmax(0,1fr)] gap-x-3 px-4 py-2 sm:grid-cols-[16px_minmax(0,1fr)_auto]">
      <Icon className={cn('mt-0.5 h-4 w-4 shrink-0', t.mark)} strokeWidth={2} aria-label={st.label} role="img" />
      <div className="min-w-0">
        <ExtLink href={p.url} className="max-w-full text-[13px] font-medium" title={p.title}>
          <span className="truncate">{p.title}</span>
        </ExtLink>
        <div className="mt-0.5 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-muted">
          <span className="inline-flex min-w-0 items-center gap-1.5">
            <RepoGlyph repo={p.repo} size="xs" />
            <span className="truncate text-fg-2" title={p.repo}>
              {repoShort(p.repo)}
            </span>
            {p.number != null && <span className="tabular text-subtle">#{p.number}</span>}
          </span>
          {p.kinds.map((k) => {
            const spec = kindSpec(k)
            const KIcon = spec.icon
            return (
              <span key={k} className="inline-flex items-center gap-1 whitespace-nowrap" title={spec.long}>
                <KIcon className={cn('h-3 w-3', spec.mark)} strokeWidth={2} aria-hidden />
                {spec.label.toLowerCase()}
              </span>
            )
          })}
          <span className="text-subtle">
            <Time iso={p.opened_at} now={now} />
          </span>
          <span className={cn('sm:hidden', t.ink)}>· {st.label}</span>
          <CiState ci={p.ci_state} className="sm:hidden" />
          {why && (
            <span className="whitespace-nowrap text-muted sm:hidden" title={why.long}>
              · by LMNOP: {why.short}
            </span>
          )}
        </div>
      </div>
      <div className="hidden flex-col items-end gap-0.5 pt-px sm:flex">
        <span className={cn('text-[12px] font-medium', st.tone === 'skip' ? 'text-muted' : t.ink)}>{st.label}</span>
        {why ? (
          <span className="text-[11.5px] whitespace-nowrap text-muted" title={why.long}>
            by LMNOP: {why.short}
          </span>
        ) : (
          <CiState ci={p.ci_state} />
        )}
      </div>
    </li>
  )
}

function CiState({ ci, className }: { ci: LmnopPr['ci_state']; className?: string }) {
  return (
    <span className={cn('inline-flex items-center gap-1 text-[11.5px] whitespace-nowrap text-muted', className)}>
      {ci ? <StatusIcon status={ci} className="h-3 w-3" /> : null}
      {ciLabel(ci)}
    </span>
  )
}

// ----------------------------------------------------------------- runs

function RunHistory({ s, now }: { s?: LmnopSummary; now: number }) {
  const q = useLmnopRuns(30)
  const runs = q.data?.runs ?? []
  // The newest run opens with its summary; after that the reader decides.
  const [picked, setPicked] = useState<number | null | undefined>(undefined)
  const open = picked === undefined ? (runs[0]?.id ?? null) : picked
  const maxCandidates = Math.max(1, ...runs.map((r) => r.candidates))
  const spend = runs.reduce((a, r) => a + (r.cost_usd ?? 0), 0)
  return (
    <Panel
      title="Runs"
      aside={
        runs.length ? (
          <span className="tabular">
            {plural(runs.length, 'run')}
            {spend > 0 ? ` · ${usd(spend)}` : ''}
          </span>
        ) : undefined
      }
    >
      {!q.data ? (
        q.isError ? (
          <SectionNotice error={q.error} what="Run history" onRetry={() => void q.refetch()} />
        ) : (
          <ListSkeleton rows={4} />
        )
      ) : !runs.length ? (
        <NotRunYet s={s} now={now} what="its runs" />
      ) : (
        <ul className="divide-y divide-row">
          {runs.map((r) => (
            <RunItem
              key={r.id}
              r={r}
              now={now}
              open={open === r.id}
              onToggle={() => setPicked(open === r.id ? null : r.id)}
              maxCandidates={maxCandidates}
            />
          ))}
        </ul>
      )}
    </Panel>
  )
}

function runDuration(r: LmnopRunSummary, now: number): number | null {
  const a = Date.parse(r.started_at)
  const b = r.finished_at ? Date.parse(r.finished_at) : r.status === 'running' ? now : NaN
  return Number.isFinite(a) && Number.isFinite(b) ? Math.max(0, (b - a) / 1000) : null
}

function runWhen(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  return `${d.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' })}, ${d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })}`
}

function RunItem({
  r,
  now,
  open,
  onToggle,
  maxCandidates,
}: {
  r: LmnopRunSummary
  now: number
  open: boolean
  onToggle: () => void
  maxCandidates: number
}) {
  const st = runStatus(r.status)
  const t = TONES[st.tone]
  const Icon = t.icon
  const id = `lmnop-run-${r.id}`
  return (
    <li className="min-w-0">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        aria-controls={id}
        className="grid w-full min-w-0 grid-cols-[16px_minmax(0,1fr)_auto] items-start gap-x-3 px-4 py-2.5 text-left transition-colors duration-100 hover:bg-hover"
      >
        <Icon className={cn('mt-0.5 h-4 w-4 shrink-0', t.mark, t.spin && 'spin')} strokeWidth={2} aria-label={st.label} role="img" />
        <span className="min-w-0">
          <span className="flex min-w-0 flex-wrap items-baseline gap-x-2">
            <span className="text-[13px] font-medium text-fg" title={formatAbsolute(r.started_at)}>
              {runWhen(r.started_at)}
            </span>
            {r.trigger === 'manual' && (
              <span
                className="rounded-[4px] border border-border px-1 text-[10.5px] font-medium text-muted"
                title={r.requested_by ? `Run now, by ${r.requested_by}` : undefined}
              >
                manual
              </span>
            )}
            {r.status !== 'succeeded' && <span className={cn('text-[12px] font-medium', t.ink)}>{st.label}</span>}
          </span>
          <span className="mt-0.5 flex min-w-0 flex-wrap items-center gap-x-2.5 gap-y-1 text-[12px] text-muted">
            <span className="tabular">
              <span className="text-fg-2">{plural(r.prs_opened, 'PR')}</span> · {r.candidates} candidates · {r.skipped} skipped
            </span>
            <YieldBar r={r} max={maxCandidates} className="hidden w-16 sm:flex" />
          </span>
        </span>
        <span className="flex items-center gap-2 pt-px">
          <span className="tabular hidden text-right text-[12px] text-muted min-[440px]:block">
            <span className="block text-fg-2">{r.cost_usd != null ? usd(r.cost_usd) : '—'}</span>
            <span className="block text-subtle">{formatDuration(runDuration(r, now))}</span>
          </span>
          <ChevronRight
            className={cn('h-4 w-4 shrink-0 text-subtle transition-transform duration-150', open && 'rotate-90')}
            aria-hidden
          />
        </span>
      </button>
      {open && <RunDetail id={id} r={r} now={now} />}
    </li>
  )
}

/** Candidates on a shared scale: the PRs it opened solid, the ones it passed on hatched. */
function YieldBar({ r, max, className }: { r: LmnopRunSummary; max: number; className?: string }) {
  const w = (n: number) => `${(Math.max(0, n) / max) * 100}%`
  return (
    <span
      className={cn('h-1.5 min-w-0 overflow-hidden rounded-full bg-track', className)}
      role="img"
      aria-label={`${r.prs_opened} PRs from ${r.candidates} candidates`}
      title={`${r.prs_opened} PRs · ${r.skipped} skipped · ${r.candidates} candidates`}
    >
      <span className="h-full bg-bar-strong" style={{ width: w(r.prs_opened) }} />
      <span className="hatch h-full" style={{ width: w(Math.max(0, r.candidates - r.prs_opened)) }} />
    </span>
  )
}

function RunDetail({ id, r, now }: { id: string; r: LmnopRunSummary; now: number }) {
  const q = useLmnopRun(r.id)
  const d = q.data
  const [showLog, setShowLog] = useState(false)
  const summary = d?.summary ?? r.summary
  return (
    <div id={id} className="pop-in min-w-0 border-t border-row bg-surface-2 px-4 py-4 sm:pl-11">
      {summary ? (
        <Markdown source={summary} />
      ) : (
        <p className="text-[13px] text-muted">
          {r.status === 'running' ? 'The agent writes its summary when the run finishes.' : 'No summary was written for this run.'}
        </p>
      )}
      <dl className="mt-3.5 flex min-w-0 flex-wrap gap-x-5 gap-y-1 text-[12px]">
        <MetaItem label="Model">{modelName(r.model)}</MetaItem>
        <MetaItem label="Took">{formatDuration(runDuration(r, now))}</MetaItem>
        <MetaItem label="Cost">{r.cost_usd != null ? usd(r.cost_usd) : '—'}</MetaItem>
        <MetaItem label="Trigger">
          {r.trigger === 'manual' && r.requested_by ? `Run now · ${r.requested_by.split('@')[0]}` : r.trigger}
        </MetaItem>
        <MetaItem label="Run">#{r.id}</MetaItem>
      </dl>
      {d && d.prs.length > 0 && (
        <ul className="mt-3 space-y-1">
          {d.prs.map((p) => {
            const st = prState(p.state)
            const PIcon = st.icon
            return (
              <li key={`${p.repo}#${p.number ?? p.opened_at}`} className="flex min-w-0 items-center gap-2 text-[12.5px]">
                <PIcon className={cn('h-3.5 w-3.5 shrink-0', TONES[st.tone].mark)} strokeWidth={2} aria-label={st.label} role="img" />
                <ExtLink href={p.url} className="min-w-0" title={p.title}>
                  <span className="truncate">
                    {repoShort(p.repo)} {p.number != null && <span className="text-muted">#{p.number}</span>}
                  </span>
                </ExtLink>
              </li>
            )
          })}
        </ul>
      )}
      {d && d.log.length > 0 && (
        <div className="mt-3">
          <Button variant="ghost" onClick={() => setShowLog((v) => !v)} className="-ml-2.5">
            <ChevronRight className={cn('h-3.5 w-3.5 transition-transform duration-150', showLog && 'rotate-90')} aria-hidden />
            {showLog ? 'Hide' : 'Show'} agent log <span className="tabular text-subtle">({d.log.length})</span>
          </Button>
          {showLog && (
            <LogViewer
              className="mt-2"
              maxHeight="280px"
              lines={d.log.map((l, i) => ({
                key: i,
                prefix: logOffset(l.at, r.started_at),
                text: l.msg,
              }))}
            />
          )}
        </div>
      )}
      {q.isError && !d && <p className="mt-3 text-[12px] text-subtle">Couldn't load this run's PRs and log. {errorDetail(q.error)}</p>}
    </div>
  )
}

/** "+3:30" since the run started: fits the log viewer's 7ch gutter. */
function logOffset(at: string, start: string): string {
  const s = Math.max(0, Math.round((Date.parse(at) - Date.parse(start)) / 1000))
  if (!Number.isFinite(s)) return ''
  return s < 3600 ? `+${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` : `+${Math.floor(s / 60)}m`
}

function MetaItem({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-baseline gap-1.5">
      <dt className="text-subtle">{label}</dt>
      <dd className="tabular text-fg-2">{children}</dd>
    </div>
  )
}

function ListSkeleton({ rows }: { rows: number }) {
  return (
    <div className="space-y-3 px-4 py-4" aria-busy="true">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="flex items-start gap-3">
          <Skeleton className="h-4 w-4 rounded-full" />
          <div className="min-w-0 flex-1 space-y-1.5">
            <Skeleton className="h-3.5 w-[min(22rem,80%)]" />
            <Skeleton className="h-3 w-40" />
          </div>
        </div>
      ))}
    </div>
  )
}

// ----------------------------------------------------------------- how it works

function whenText(s?: LmnopSummary): string {
  const label = s ? pillState(s).label : 'Daily at 09:00 UTC'
  if (label === 'Switched off') return 'Switched off (LMNOP_ENABLED is false).'
  if (label === 'Paused') return 'Paused: only Run now starts a run.'
  return `${label}, plus Run now (both from the schedule button up top).`
}

function HowItWorks({ s, className }: { s?: LmnopSummary; className?: string }) {
  const slug = s?.github_app.slug
  return (
    <Panel
      className={className}
      title="How LMNOP works"
      aside={
        slug && s?.github_app.configured ? (
          <ExtLink href={`https://github.com/apps/${slug}`} className="text-muted">
            GitHub App
          </ExtLink>
        ) : undefined
      }
    >
      <dl className="grid min-w-0 grid-cols-1 gap-x-5 gap-y-1 px-4 py-4 text-[13px] leading-5 sm:grid-cols-[88px_minmax(0,1fr)] sm:gap-y-3 [&>dd]:mb-2.5 sm:[&>dd]:mb-0 [&>dd:last-child]:mb-0">
        <dt className="text-muted">When</dt>
        <dd className="min-w-0 text-fg-2">
          {whenText(s)} A {s?.tick_minutes ?? 15}-minute check starts LMNOP only when a run is due; missed slots catch up
          once.
        </dd>
        <dt className="text-muted">Reads</dt>
        <dd className="min-w-0 text-fg-2">
          The last {s?.window_days ?? 7} days of Roadrunner (Woodpecker + Dagger) runs in Exowatt-Labs, Exowatt-EMS and
          Exowatt-ExoDyne.
        </dd>
        <dt className="text-muted">Looks for</dt>
        <dd className="min-w-0">
          <ul className="space-y-1.5">
            {KIND_ORDER.map((k) => (
              <li key={k} className="flex min-w-0 items-start gap-2">
                <KindChip kind={k} className="mt-px" />
                <span className="min-w-0 text-fg-2">{kindSpec(k).long.replace(/^[^:]+:\s*/, '')}</span>
              </li>
            ))}
          </ul>
        </dd>
        <dt className="text-muted">Acts</dt>
        <dd className="min-w-0 text-fg-2">
          Claude Opus 5.5 at high effort writes the fix and opens a PR
          {slug ? (
            <>
              {' '}
              as <span className="mono text-[12px] text-fg">{slug}</span>
            </>
          ) : null}
          . It merges its own PR once CI is green on an up-to-date branch, and closes one that conflicts, stays
          red for a day or sits open for 3 days, so a later run can redo the fix.
        </dd>
        <dt className="text-muted">Limits</dt>
        <dd className="min-w-0 text-fg-2">
          At most <span className="font-medium text-fg">one new PR per repo per UTC day</span>, with no cap across repos,
          and never a second while one is open. A run works up to {s?.parallel ?? 2} repos at once, about{' '}
          {s?.repo_minutes ?? 25} minutes each, and stops at {s?.run_minutes ?? 45} minutes; it is capped at 3 GB of
          memory so it never slows this console.
        </dd>
      </dl>
    </Panel>
  )
}
