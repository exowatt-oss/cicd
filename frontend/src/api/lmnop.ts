import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { ApiError, fetchApi } from './client'

/** Mirrors docs/lmnop-contract.md (`/api/lmnop/*`). */

export type LmnopRunStatus = 'running' | 'succeeded' | 'failed' | 'partial'
export type LmnopKind = 'flaky' | 'failing' | 'slow' | 'queue_hog'
export type LmnopPrState = 'open' | 'merged' | 'closed'
export type LmnopBlockedReason =
  | 'pr_opened_today'
  | 'open_pr_exists'
  // the review cooldown (docs/lmnop.md rule 7)
  | 'reviewed_recently'
  | 'closed_stuck_recently'

export interface LmnopRunSummary {
  id: number
  started_at: string
  finished_at: string | null
  status: LmnopRunStatus
  trigger: 'cron' | 'manual'
  candidates: number
  prs_opened: number
  skipped: number
  model: string | null
  cost_usd: number | null
  /** Markdown the agent wrote at the end of the run (untrusted: rendered as text). */
  summary: string | null
  /** The schedule slot a cron run covers. */
  slot_at?: string | null
  /** Who pressed "Run now" (trigger = manual). */
  requested_by?: string | null
}

export interface LmnopSummary {
  /** Runs on its own: LMNOP_ENABLED and the schedule isn't paused. */
  enabled: boolean
  /** The stored schedule as cron, UTC; "" when paused. */
  schedule: string
  /** The next slot, or the next 15-minute check when a run is due now; null = nothing scheduled. */
  next_run_at: string | null
  last_run: LmnopRunSummary | null
  window_days: number
  totals: {
    runs: number
    prs_opened: number
    prs_merged: number
    repos_touched: number
    /** PRs LMNOP closed because they were stuck (additive). */
    prs_closed_stuck?: number
  }
  today: { date: string; prs_opened: number; repos_with_pr_today: string[] }
  github_app: { configured: boolean; slug: string | null }
  /** Degradations the backend reports instead of failing (no database, no GitHub App…). */
  problems?: string[]
  // Run schedule (additive; absent on older backends).
  schedule_mode?: LmnopScheduleMode
  /** "Every 6 hours" · "Daily at 09:00 UTC" · "Weekly on Mon at 09:00 UTC" · "Paused". */
  schedule_description?: string
  /** LMNOP_ENABLED=false: nothing runs, not even Run now. */
  switched_off?: boolean
  run_requested_at?: string | null
  run_requested_by?: string | null
  next_tick_at?: string | null
  tick_minutes?: number
  // Parallel runs (additive): repo workers at once, each one's time box, the run's hard cap.
  parallel?: number
  repo_minutes?: number
  run_minutes?: number
}

export type LmnopScheduleMode = 'paused' | 'every_n_hours' | 'daily' | 'weekly'

/** PUT /api/lmnop/schedule. weekday: 0 = Monday … 6 = Sunday; hours are UTC. */
export interface LmnopScheduleIn {
  mode: LmnopScheduleMode
  every_hours: number
  hour_utc: number
  weekday: number
}

export interface LmnopScheduleEvent {
  at: string
  actor: string
  action: 'schedule' | 'run_now' | 'cancel_run_now' | string
  detail: Record<string, unknown>
}

export interface LmnopSchedule extends LmnopScheduleIn {
  description: string
  /** Equivalent cron (UTC); "" when paused. */
  cron: string
  /** LMNOP_ENABLED: the hard switch on top of the schedule. */
  enabled: boolean
  next_run_at: string | null
  next_slot_at?: string | null
  next_tick_at: string
  tick_minutes: number
  /** The next check starts a run. */
  due?: boolean
  running_run_id?: number | null
  run_requested_at: string | null
  run_requested_by: string | null
  updated_by: string | null
  updated_at: string | null
  /** The caller may change it (LMNOP_ADMIN_EMAILS). */
  can_edit: boolean
  history?: LmnopScheduleEvent[]
  problem?: string | null
}

export interface LmnopFindingMetrics {
  runs: number
  fail_rate: number | null
  flake_count: number | null
  p50_duration_s: number | null
  p95_duration_s: number | null
  queue_wait_p95_s: number | null
  ci_minutes: number | null
  worst_step: string | null
  top_failing_tests?: string[]
}

export interface LmnopSamplePipeline {
  number: number
  status: string
  url: string | null
}

export interface LmnopFinding {
  repo: string
  kind: LmnopKind
  /** 0–100, ranking within the window. */
  score: number
  headline: string
  metrics: LmnopFindingMetrics
  sample_pipelines: LmnopSamplePipeline[]
  eligible_today: boolean
  blocked_reason: LmnopBlockedReason | null
  /** Woodpecker repo id: links the target to the cicd repository page. */
  repo_id?: number | null
}

export interface LmnopFindingsOut {
  generated_at: string | null
  window_days: number
  findings: LmnopFinding[]
  /** Which history the analyzer read ("analytics" | "woodpecker"). */
  source?: string | null
  /** Why the analyzer couldn't produce findings (e.g. Woodpecker not configured). */
  problem?: string | null
}

export interface LmnopPr {
  repo: string
  number: number | null
  url: string | null
  title: string
  opened_at: string
  /** UTC day the PR counts against (the one-per-repo-per-day rule). */
  day: string
  state: LmnopPrState
  kinds: LmnopKind[]
  run_id: number | null
  ci_state: 'success' | 'failure' | 'pending' | null
  branch?: string | null
  closed_at?: string | null
  /** Set when LMNOP closed it as stuck (conflict, red CI for a day, open for days). */
  close_reason?: LmnopCloseReason | null
}

export type LmnopCloseReason = 'conflict' | 'red_ci' | 'stale'

export interface LmnopRunLogLine {
  at: string
  msg: string
}

export interface LmnopRunDetail extends LmnopRunSummary {
  findings: LmnopFinding[]
  prs: LmnopPr[]
  log: LmnopRunLogLine[]
}

export interface LmnopBackronymOut {
  index: number
  text: string
  words: string[]
}

// ----------------------------------------------------------------- fetchers

export const fetchLmnopSummary = () => fetchApi<LmnopSummary>('/lmnop/summary')
export const fetchLmnopRuns = (limit = 30) => fetchApi<{ runs: LmnopRunSummary[] }>(`/lmnop/runs?limit=${limit}`)
export const fetchLmnopRun = (id: number) => fetchApi<LmnopRunDetail>(`/lmnop/runs/${id}`)
export const fetchLmnopFindings = (windowDays = 7) =>
  fetchApi<LmnopFindingsOut>(`/lmnop/findings?window_days=${windowDays}`)
export const fetchLmnopPrs = (limit = 100) => fetchApi<{ prs: LmnopPr[] }>(`/lmnop/prs?limit=${limit}`)
export const fetchLmnopSchedule = () => fetchApi<LmnopSchedule>('/lmnop/schedule')
export const fetchLmnopBackronym = (not?: number | null) =>
  fetchApi<LmnopBackronymOut>(`/lmnop/backronym${not != null ? `?not=${not}` : ''}`)

// ----------------------------------------------------------------- hooks

/** A missing route (backend not deployed yet) won't appear by retrying; anything else gets one retry. */
function retry(count: number, err: unknown): boolean {
  if (err instanceof ApiError && err.status >= 400 && err.status < 500) return false
  return count < 1
}

// LMNOP runs a few times a day at most; a minute is live enough for PR/CI state and the countdown's anchor.
const SLOW_MS = 60_000

export function useLmnopSummary() {
  return useQuery({
    queryKey: ['lmnop', 'summary'],
    queryFn: fetchLmnopSummary,
    refetchInterval: SLOW_MS,
    staleTime: 15_000,
    retry,
  })
}

export function useLmnopRuns(limit = 30) {
  return useQuery({
    queryKey: ['lmnop', 'runs', limit],
    queryFn: () => fetchLmnopRuns(limit),
    refetchInterval: SLOW_MS,
    staleTime: 15_000,
    retry,
  })
}

export function useLmnopRun(id: number | null) {
  return useQuery({
    queryKey: ['lmnop', 'run', id],
    queryFn: () => fetchLmnopRun(id as number),
    enabled: id != null,
    staleTime: 30_000,
    retry,
  })
}

export function useLmnopFindings(windowDays = 7) {
  return useQuery({
    queryKey: ['lmnop', 'findings', windowDays],
    queryFn: () => fetchLmnopFindings(windowDays),
    // The analyzer reads the collector's history; minutes-fresh is plenty.
    refetchInterval: 5 * SLOW_MS,
    staleTime: 60_000,
    placeholderData: keepPreviousData,
    retry,
  })
}

export function useLmnopPrs(limit = 100) {
  return useQuery({
    queryKey: ['lmnop', 'prs', limit],
    queryFn: () => fetchLmnopPrs(limit),
    refetchInterval: SLOW_MS,
    staleTime: 15_000,
    retry,
  })
}

// ----------------------------------------------------------------- run schedule

const SCHEDULE_KEY = ['lmnop', 'schedule'] as const

/** The schedule, with `can_edit` for the signed-in user. Fetched while the editor is open. */
export function useLmnopSchedule(enabled = true) {
  return useQuery({
    queryKey: SCHEDULE_KEY,
    queryFn: fetchLmnopSchedule,
    enabled,
    refetchInterval: enabled ? 30_000 : false,
    staleTime: 10_000,
    retry,
  })
}

function useScheduleMutation<V>(
  mutationFn: (v: V) => Promise<LmnopSchedule>,
  optimistic?: (v: V, prev: LmnopSchedule) => Partial<LmnopSchedule>,
) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn,
    // Optimistic: the editor and the header pill show the new state at once; an error rolls back.
    onMutate: async (v: V) => {
      if (!optimistic) return {}
      await qc.cancelQueries({ queryKey: SCHEDULE_KEY })
      const prev = qc.getQueryData<LmnopSchedule>(SCHEDULE_KEY)
      const prevSummary = qc.getQueryData<LmnopSummary>(['lmnop', 'summary'])
      if (prev) {
        const patch = optimistic(v, prev)
        qc.setQueryData<LmnopSchedule>(SCHEDULE_KEY, { ...prev, ...patch })
        if (prevSummary) {
          qc.setQueryData<LmnopSummary>(['lmnop', 'summary'], {
            ...prevSummary,
            ...(patch.mode ? { schedule_mode: patch.mode } : {}),
            ...(patch.description ? { schedule_description: patch.description } : {}),
            ...('run_requested_at' in patch
              ? { run_requested_at: patch.run_requested_at, run_requested_by: patch.run_requested_by }
              : {}),
          })
        }
      }
      return { prev, prevSummary }
    },
    onError: (_e, _v, ctx) => {
      if (ctx?.prev) qc.setQueryData(SCHEDULE_KEY, ctx.prev)
      if (ctx?.prevSummary) qc.setQueryData(['lmnop', 'summary'], ctx.prevSummary)
    },
    onSuccess: (out) => qc.setQueryData(SCHEDULE_KEY, out),
    // The server is the truth: next_run_at, enabled and the history come from it.
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: SCHEDULE_KEY })
      void qc.invalidateQueries({ queryKey: ['lmnop', 'summary'] })
    },
  })
}

export function useSetLmnopSchedule(describe: (v: LmnopScheduleIn) => string) {
  return useScheduleMutation(
    (body: LmnopScheduleIn) => fetchApi<LmnopSchedule>('/lmnop/schedule', { method: 'PUT', body }),
    (v) => ({ ...v, description: describe(v) }),
  )
}

export function useLmnopRunNow(me?: string | null) {
  return useScheduleMutation(
    () => fetchApi<LmnopSchedule>('/lmnop/run-now', { method: 'POST' }),
    () => ({ run_requested_at: new Date().toISOString(), run_requested_by: me ?? null }),
  )
}

export function useCancelLmnopRunNow() {
  return useScheduleMutation(
    () => fetchApi<LmnopSchedule>('/lmnop/run-now', { method: 'DELETE' }),
    () => ({ run_requested_at: null, run_requested_by: null }),
  )
}
