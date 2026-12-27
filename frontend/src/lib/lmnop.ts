/** Display helpers for the LMNOP page (pure, unit-tested). */
import {
  Dices,
  GitMerge,
  GitPullRequest,
  GitPullRequestClosed,
  Hourglass,
  OctagonX,
  Timer,
  type LucideIcon,
} from 'lucide-react'

import type {
  LmnopBlockedReason,
  LmnopFinding,
  LmnopFindingMetrics,
  LmnopKind,
  LmnopPr,
  LmnopPrState,
  LmnopRunStatus,
  LmnopScheduleIn,
  LmnopSummary,
} from '@/api/lmnop'
import type { Tone } from '@/lib/status'

import BACKRONYM_LIST from './lmnopBackronyms.json'

// ----------------------------------------------------------------- backronyms

export interface Backronym {
  /** Always five: "LMNOP" then the M, N, O and P words (a word may carry a small joiner: "Mops up"). */
  words: string[]
  /** Lower-case trailing words that are not part of the acronym ("flakes", "— then fixes them"). */
  tail: string
  text: string
}

export const BACKRONYMS: Backronym[] = BACKRONYM_LIST

/** localStorage key of the last expansion shown, so the next visit never repeats it. */
export const LAST_BACKRONYM_KEY = 'lmnop_last_backronym'

/** A random index in [0, n) that is never `not` (when there is a choice). */
export function pickBackronym(n: number, not: number | null | undefined, rand: () => number = Math.random): number {
  if (n <= 1) return 0
  const avoid = not != null && Number.isInteger(not) && not >= 0 && not < n ? not : null
  if (avoid == null) return Math.min(n - 1, Math.floor(rand() * n))
  const i = Math.min(n - 2, Math.floor(rand() * (n - 1)))
  return i >= avoid ? i + 1 : i
}

export function readLastBackronym(): number | null {
  try {
    const v = localStorage.getItem(LAST_BACKRONYM_KEY)
    if (v == null) return null
    const n = Number(v)
    return Number.isInteger(n) ? n : null
  } catch {
    return null
  }
}

export function writeLastBackronym(i: number): void {
  try {
    localStorage.setItem(LAST_BACKRONYM_KEY, String(i))
  } catch {
    /* private mode: the next visit may repeat, nothing else breaks */
  }
}

/** "Mends" → ["M", "ends"]; "Order in" → ["O", "rder in"]. */
export function splitInitial(word: string): [string, string] {
  return [word.slice(0, 1), word.slice(1)]
}

/**
 * The recursion unrolled: the leading "LMNOP" replaced by its own expansion, `depth` times.
 * depth 2 → "((LMNOP Mends …) Mends …) Mends …".
 */
export function unroll(b: Backronym, depth: number): string {
  const rest = [...b.words.slice(1), b.tail].filter(Boolean).join(' ')
  let s = `LMNOP ${rest}`
  for (let k = 0; k < depth; k++) s = `(${s}) ${rest}`
  return s
}

// ----------------------------------------------------------------- kinds

export interface KindSpec {
  label: string
  /** What put a pipeline in this bucket (tooltip, legend). */
  long: string
  icon: LucideIcon
  /** Tinted chip: background + ink. */
  chip: string
  /** Icon / glyph colour. */
  mark: string
  /** The metric that earned the kind, emphasised in the leaderboard. */
  metric: keyof LmnopFindingMetrics
}

export const KINDS: Record<LmnopKind, KindSpec> = {
  flaky: {
    label: 'Flaky',
    long: 'Flaky: fails, then passes on a rerun of the same commit',
    icon: Dices,
    chip: 'bg-k-flaky-soft text-k-flaky-ink',
    mark: 'text-k-flaky',
    metric: 'flake_count',
  },
  failing: {
    label: 'Failing',
    long: 'Failing: a high share of runs end red',
    icon: OctagonX,
    chip: 'bg-fail-soft text-fail-ink',
    mark: 'text-fail',
    metric: 'fail_rate',
  },
  slow: {
    label: 'Slow',
    long: 'Slow: a long p95 run time',
    icon: Timer,
    chip: 'bg-k-slow-soft text-k-slow-ink',
    mark: 'text-k-slow',
    metric: 'p95_duration_s',
  },
  queue_hog: {
    label: 'Queue hog',
    long: 'Queue hog: holds agent slots long enough that other runs wait',
    icon: Hourglass,
    chip: 'bg-k-queue-soft text-k-queue-ink',
    mark: 'text-k-queue',
    metric: 'queue_wait_p95_s',
  },
}

export const KIND_ORDER: LmnopKind[] = ['failing', 'flaky', 'slow', 'queue_hog']

export function kindSpec(kind: string): KindSpec {
  return KINDS[kind as LmnopKind] ?? { ...KINDS.slow, label: humanize(kind), long: humanize(kind), metric: 'runs' }
}

function humanize(s: string): string {
  const t = s.replace(/[_-]+/g, ' ').trim()
  return t ? t[0].toUpperCase() + t.slice(1) : '—'
}

// ----------------------------------------------------------------- targets

/** A repo on the leaderboard: its findings (best first), one PR at most per day. */
export interface Target {
  repo: string
  score: number
  findings: LmnopFinding[]
  metrics: LmnopFindingMetrics
  eligible: boolean
  blocked: LmnopBlockedReason | null
}

/**
 * Findings → one target per repo (a repo gets at most one PR a day, whatever mix of
 * kinds it shows). Eligible repos first, then by best score.
 */
export function toTargets(findings: LmnopFinding[]): Target[] {
  const byRepo = new Map<string, LmnopFinding[]>()
  for (const f of findings) {
    const list = byRepo.get(f.repo)
    if (list) list.push(f)
    else byRepo.set(f.repo, [f])
  }
  const out: Target[] = []
  for (const [repo, list] of byRepo) {
    const sorted = [...list].sort((a, b) => b.score - a.score)
    const top = sorted[0]
    const metrics = { ...top.metrics }
    for (const f of sorted.slice(1)) {
      for (const k of Object.keys(metrics) as (keyof LmnopFindingMetrics)[]) {
        if (metrics[k] == null && f.metrics[k] != null) (metrics as Record<string, unknown>)[k] = f.metrics[k]
      }
    }
    const eligible = sorted.some((f) => f.eligible_today)
    out.push({
      repo,
      score: top.score,
      findings: sorted,
      metrics,
      eligible,
      blocked: eligible ? null : (sorted.find((f) => f.blocked_reason)?.blocked_reason ?? null),
    })
  }
  return out.sort((a, b) => Number(b.eligible) - Number(a.eligible) || b.score - a.score || a.repo.localeCompare(b.repo))
}

export function blockedLabel(reason: LmnopBlockedReason | string | null | undefined): string {
  if (reason === 'pr_opened_today') return 'PR opened today'
  if (reason === 'open_pr_exists') return 'Open PR exists'
  if (reason === 'reviewed_recently') return 'Reviewed recently'
  if (reason === 'closed_stuck_recently') return 'Closed as stuck recently'
  return reason ? humanize(reason) : 'Not eligible'
}

// ----------------------------------------------------------------- PRs

export interface PrStateSpec {
  label: string
  icon: LucideIcon
  tone: Tone
}

export const PR_STATES: Record<LmnopPrState, PrStateSpec> = {
  open: { label: 'Open', icon: GitPullRequest, tone: 'run' },
  merged: { label: 'Merged', icon: GitMerge, tone: 'ok' },
  closed: { label: 'Closed', icon: GitPullRequestClosed, tone: 'skip' },
}

export function prState(state: string): PrStateSpec {
  return PR_STATES[state as LmnopPrState] ?? { label: humanize(state), icon: GitPullRequest, tone: 'idle' }
}

/** Why LMNOP closed one of its own PRs (refresh-prs; docs/lmnop.md rule 6). */
export const CLOSE_REASONS: Record<string, { short: string; long: string }> = {
  conflict: {
    short: 'conflicted',
    long: 'Closed by LMNOP: it conflicted with the base branch and Update branch could not fix it. After a cooldown, a later run redoes the fix on the current branch.',
  },
  red_ci: {
    short: 'CI red for a day',
    long: 'Closed by LMNOP: CI stayed red on its head for more than 24 hours. After a cooldown, a later run redoes the fix on the current branch.',
  },
  stale: {
    short: 'open 3+ days',
    long: 'Closed by LMNOP: open for more than 3 days without merging. After a cooldown, a later run redoes the fix on the current branch.',
  },
}

export function ciLabel(ci: string | null | undefined): string {
  if (ci === 'success') return 'CI passing'
  if (ci === 'failure') return 'CI failing'
  if (ci === 'pending') return 'CI running'
  return 'No CI yet'
}

export interface PrDay {
  day: string
  prs: LmnopPr[]
}

/** PRs grouped by the UTC day they count against, newest day first. */
export function groupPrsByDay(prs: LmnopPr[]): PrDay[] {
  const m = new Map<string, LmnopPr[]>()
  for (const p of prs) {
    const day = p.day || p.opened_at.slice(0, 10)
    const list = m.get(day)
    if (list) list.push(p)
    else m.set(day, [p])
  }
  return [...m.entries()]
    .sort((a, b) => b[0].localeCompare(a[0]))
    .map(([day, list]) => ({ day, prs: list.sort((a, b) => b.opened_at.localeCompare(a.opened_at)) }))
}

/** The UTC calendar day of `now` ("2026-10-25"). */
export function utcDay(now: number): string {
  return new Date(now).toISOString().slice(0, 10)
}

/** "Today", "Yesterday", else "Mon, Oct 19" (UTC days). */
export function dayHeading(day: string, now: number): string {
  const today = utcDay(now)
  if (day === today) return 'Today'
  if (day === utcDay(now - 86_400_000)) return 'Yesterday'
  const d = new Date(`${day}T12:00:00Z`)
  if (Number.isNaN(d.getTime())) return day
  const sameYear = d.getUTCFullYear() === new Date(now).getUTCFullYear()
  return d.toLocaleDateString('en-US', {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    year: sameYear ? undefined : 'numeric',
    timeZone: 'UTC',
  })
}

// ----------------------------------------------------------------- runs

export function runStatus(status: LmnopRunStatus | string): { tone: Tone; label: string } {
  switch (status) {
    case 'running':
      return { tone: 'run', label: 'Running' }
    case 'succeeded':
      return { tone: 'ok', label: 'Succeeded' }
    case 'failed':
      return { tone: 'fail', label: 'Failed' }
    case 'partial':
      return { tone: 'warn', label: 'Partial' }
    default:
      return { tone: 'idle', label: humanize(String(status)) }
  }
}

/** "claude-opus" → "Claude Opus"; "anthropic/claude-opus-5-5" → "Claude Opus 5.5". */
export function modelName(model?: string | null): string {
  if (!model) return '—'
  const bare = model.trim().replace(/^.*\//, '')
  const m = bare.match(/^(.*?)-(\d+)-(\d+)$/)
  const [base, ver] = m ? [m[1], `${m[2]}.${m[3]}`] : [bare, '']
  const words = base.split(/[-_\s]+/).filter(Boolean).map((w) => w[0].toUpperCase() + w.slice(1))
  return [...words, ver].filter(Boolean).join(' ')
}

// ----------------------------------------------------------------- time

const pad = (n: number) => String(n).padStart(2, '0')

/** Time left until `iso`: "13h 09m 05s", "4m 05s", "42s"; "due now" once it has passed. */
export function countdown(iso: string | null | undefined, now: number): string {
  if (!iso) return '—'
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return '—'
  const s = Math.floor((t - now) / 1000)
  if (s <= 0) return 'due now'
  const d = Math.floor(s / 86_400)
  const h = Math.floor((s % 86_400) / 3600)
  const m = Math.floor((s % 3600) / 60)
  const r = s % 60
  if (d) return `${d}d ${h}h ${pad(m)}m`
  if (h) return `${h}h ${pad(m)}m ${pad(r)}s`
  if (m) return `${m}m ${pad(r)}s`
  return `${r}s`
}

/** A calm countdown for prose: "16h 40m", "2d 9h", "12m", "under a minute". */
export function countdownShort(iso: string | null | undefined, now: number): string {
  if (!iso) return '—'
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return '—'
  const m = Math.floor((t - now) / 60_000)
  if (m < 1) return 'under a minute'
  const d = Math.floor(m / 1440)
  const h = Math.floor((m % 1440) / 60)
  if (d) return h ? `${d}d ${h}h` : `${d}d`
  if (h) return m % 60 ? `${h}h ${m % 60}m` : `${h}h`
  return `${m}m`
}

/** The backend's cron form of a schedule → its words ("0 9 * * *" → "Daily at 09:00 UTC",
 *  every-6-hours → "Every 6 hours"); anything else is shown as the cron itself. "" = paused. */
export function scheduleLabel(cron?: string | null): string {
  if (cron == null) return '—'
  const c = cron.trim()
  if (!c) return 'Paused'
  const p = c.split(/\s+/)
  if (p.length === 5 && p[0] === '0' && p.slice(2).every((x) => x === '*')) {
    if (p[1] === '*') return 'Every hour'
    const every = /^\*\/(\d+)$/.exec(p[1])
    if (every) return Number(every[1]) === 1 ? 'Every hour' : `Every ${Number(every[1])} hours`
  }
  if (p.length === 5 && /^\d+$/.test(p[0]) && /^\d+$/.test(p[1]) && p[2] === '*' && p[3] === '*') {
    const at = `${pad(Number(p[1]))}:${pad(Number(p[0]))} UTC`
    if (p[4] === '*') return `Daily at ${at}`
    if (/^[0-6]$/.test(p[4])) return `Weekly on ${WEEKDAYS[(Number(p[4]) + 6) % 7]} at ${at}`
  }
  return `cron ${c} (UTC)`
}

// ----------------------------------------------------------------- run schedule
// Mirrors backend/src/app/lmnop/schedule.py (everything UTC; slots on the hour).

export const EVERY_HOURS = [1, 2, 3, 4, 6, 8, 12] as const

/** 0 = Monday, as the API sends it. */
export const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'] as const
export const WEEKDAYS_LONG = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'] as const

export const hhmm = (hour: number) => `${pad(hour)}:00`

/** "Paused" · "Every hour" · "Every 6 hours" · "Daily at 09:00 UTC" · "Weekly on Mon at 09:00 UTC". */
export function describeSchedule(s: LmnopScheduleIn): string {
  if (s.mode === 'paused') return 'Paused'
  if (s.mode === 'every_n_hours') return s.every_hours === 1 ? 'Every hour' : `Every ${s.every_hours} hours`
  if (s.mode === 'daily') return `Daily at ${hhmm(s.hour_utc)} UTC`
  return `Weekly on ${WEEKDAYS[s.weekday]} at ${hhmm(s.hour_utc)} UTC`
}

const HOUR_MS = 3_600_000
const DAY_MS = 24 * HOUR_MS

/** The most recent slot at or before `now` (ms epoch), or null when paused. */
export function latestSlot(s: LmnopScheduleIn, now: number): number | null {
  const d = new Date(now)
  const dayStart = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate())
  if (s.mode === 'every_n_hours') {
    return dayStart + Math.floor(d.getUTCHours() / s.every_hours) * s.every_hours * HOUR_MS
  }
  if (s.mode === 'daily') {
    const c = dayStart + s.hour_utc * HOUR_MS
    return c <= now ? c : c - DAY_MS
  }
  if (s.mode === 'weekly') {
    const monday0 = (d.getUTCDay() + 6) % 7 // JS: 0 = Sunday
    const c = dayStart - ((monday0 - s.weekday + 7) % 7) * DAY_MS + s.hour_utc * HOUR_MS
    return c <= now ? c : c - 7 * DAY_MS
  }
  return null
}

/** The first slot strictly after `now`, or null when paused. */
export function nextSlot(s: LmnopScheduleIn, now: number): number | null {
  const last = latestSlot(s, now)
  if (last == null) return null
  const step = s.mode === 'every_n_hours' ? s.every_hours * HOUR_MS : s.mode === 'daily' ? DAY_MS : 7 * DAY_MS
  return last + step
}

/** "00:00 · 06:00 · 12:00 · 18:00" — the UTC hours an every-N-hours schedule runs at. */
export function slotHours(every: number): string {
  const hours = Array.from({ length: Math.floor(24 / every) }, (_, i) => i * every)
  return hours.length > 8 ? `${hhmm(0)}, ${hhmm(every)} … ${hhmm(hours[hours.length - 1])}` : hours.map(hhmm).join(' · ')
}

/** A UTC hour in the reader's zone ("5:00 AM"), on the day `now` falls in; null when the reader is on UTC. */
export function localHour(hourUtc: number, now: number): string | null {
  const d = new Date(now)
  const t = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate(), hourUtc))
  if (t.getTimezoneOffset() === 0) return null
  return t.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
}

/** The reader's short zone name ("EDT"), for "09:00 UTC · 5:00 AM EDT". */
export function localZone(now: number): string {
  const part = new Intl.DateTimeFormat(undefined, { timeZoneName: 'short' })
    .formatToParts(new Date(now))
    .find((p) => p.type === 'timeZoneName')
  return part?.value ?? 'local'
}

/** What the header pill says: the schedule, or why nothing runs. Works with older backends too. */
export function pillState(s: LmnopSummary): { label: string; tone: 'ok' | 'warn'; requested: boolean } {
  if (s.switched_off) return { label: 'Switched off', tone: 'warn', requested: false }
  const label = s.schedule_description || (s.enabled ? scheduleLabel(s.schedule) : 'Paused')
  return { label, tone: label === 'Paused' ? 'warn' : 'ok', requested: !!s.run_requested_at }
}

/** "Tue 09:00 UTC"; "Nov 2, 09:00 UTC" when it's six days out or more (a weekday would be ambiguous). */
export function utcLabel(iso: string, now: number): string {
  const d = new Date(iso)
  const time = `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())} UTC`
  const far = Math.abs(d.getTime() - now) >= 6 * DAY_MS
  const day = far
    ? `${d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' })},`
    : d.toLocaleDateString('en-US', { weekday: 'short', timeZone: 'UTC' })
  return `${day} ${time}`
}

/** The page's one-liner opener: "Every day at 09:00 UTC", "Every 6 hours", "Every Monday at 09:00 UTC". */
export function cadence(s?: Pick<LmnopSummary, 'schedule' | 'schedule_mode' | 'schedule_description'>): string {
  const label = s ? (s.schedule_description ?? scheduleLabel(s.schedule)) : 'Daily at 09:00 UTC'
  if (s?.schedule_mode === 'paused' || label === 'Paused') return 'When someone starts a run,'
  if (label.startsWith('Daily at ')) return `Every day at ${label.slice(9)}`
  const weekly = /^Weekly on (\w{3}) at (.+)$/.exec(label)
  if (weekly) {
    const i = WEEKDAYS.indexOf(weekly[1] as (typeof WEEKDAYS)[number])
    return `Every ${i >= 0 ? WEEKDAYS_LONG[i] : weekly[1]} at ${weekly[2]}`
  }
  if (label.startsWith('Every ')) return label
  return 'On its schedule'
}

/** A UTC instant as the reader's local "Mon 05:00" (or "Oct 26, 05:00" further out). */
export function whenLocal(iso: string | null | undefined, now: number): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  const time = d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
  const days = Math.abs(d.getTime() - now) / 86_400_000
  if (days < 6) return `${d.toLocaleDateString(undefined, { weekday: 'short' })} ${time}`
  return `${d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}, ${time}`
}

/** 812 CI minutes → "13h 32m"; 45 → "45m". */
export function ciTime(minutes: number | null | undefined): string {
  if (minutes == null || Number.isNaN(minutes)) return '—'
  const m = Math.round(minutes)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60)
  return m % 60 ? `${h}h ${m % 60}m` : `${h}h`
}
