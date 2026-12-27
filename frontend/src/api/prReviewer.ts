import { keepPreviousData, useQuery } from '@tanstack/react-query'

import { fetchApi } from './client'
import type { Problem, UpstreamStatus } from './types'

/** Mirrors the PR reviewer section of backend/src/app/schemas.py. */

export interface PrrOrg {
  org: string
  installation_id?: number | null
  repos_covered?: number | null
  cutoff?: string | null
}

export interface PrrActive {
  repo: string
  pr: number
  pr_url?: string | null
  kind?: string | null
  started_at?: string | null
  ready_at?: string | null
}

export interface PrrPoller {
  state: string
  last_poll_at?: string | null
  last_error?: string | null
  last_error_at?: string | null
  running: PrrActive[]
  queued: PrrActive[]
}

export interface PrrBudget {
  monthly_cap_usd?: number | null
  spend_usd?: number | null
  window_reset_at?: string | null
  guard: string
}

export interface PrrSkip {
  reason: string
  count: number
}

export interface PrrTotals {
  reviews_posted: number
  billed_reviews: number
  cost_usd: number
  tokens_in: number
  tokens_out: number
  tokens_cached: number
  inline_comments: number
  skipped_total: number
  skipped: PrrSkip[]
}

export interface PrrDay {
  date: string
  reviews: number
  cost_usd: number
  skipped: number
}

export interface PrrRepo {
  repo: string
  url?: string | null
  reviews: number
  cost_usd: number
  last_review_at?: string | null
}

export interface PrrEngine {
  /** `v2_a57` (Wingman v2) or `sol_prod` (legacy single-model). */
  name: string
  label?: string | null
  router?: string | null
  /** `active` | `fallback_sol_lanes` | `disabled` */
  router_status?: string | null
  models: string[]
  kv_stagger_s?: number | null
  /** How long the Graft ONNX session took to compile/load, ms; null when not loaded. */
  graft_load_ms?: number | null
}

/** Graft lanes: T0 Fast Lane (Terra), T1 Balanced Lane (Sol), T2 Parallel Squad (Sol workers + Luna). */
export type PrrTier = 'T0' | 'T1' | 'T2'

/** The window's routing roll-up; absent from reviewers that predate route telemetry. */
export interface PrrRoutingSummary {
  classified_reviews: number
  graft_classified: number
  fallback_reviews: number
  tiers: Record<PrrTier, number>
  /** Graft CPU time per review; null when nothing was scored by Graft. */
  graft_cpu_ms_p50?: number | null
  graft_cpu_ms_p95?: number | null
  graft_cpu_ms_avg?: number | null
  total_hunks: number
}

export interface PrrModelBreakdown {
  model: string
  calls: number
  cost_usd: number
  tokens_in: number
  tokens_out: number
  tokens_cached: number
}

export interface PrrDerived {
  cost_per_review?: number | null
  cost_per_review_p50?: number | null
  latency_p50_s?: number | null
  wait_p50_s?: number | null
  p50_sample: number
  p50_complete: boolean
  run_rate_days?: number | null
  projected_monthly_usd?: number | null
  copilot_usd_per_review?: number | null
  copilot_estimate_usd?: number | null
  saving_usd?: number | null
  comments_per_review?: number | null
  /** Cached share of input tokens, percent. */
  cache_hit_pct?: number | null
}

export interface PrReviewerSummaryOut {
  upstream: UpstreamStatus
  problem?: Problem | null
  stale: boolean
  fetched_at?: string | null
  days: number
  generated_at?: string | null
  version?: string | null
  model?: string | null
  effort?: string | null
  orgs: PrrOrg[]
  poller?: PrrPoller | null
  budget?: PrrBudget | null
  totals?: PrrTotals | null
  daily: PrrDay[]
  by_repo: PrrRepo[]
  engine?: PrrEngine | null
  /** Empty from reviewers that predate Wingman v2. */
  by_model?: PrrModelBreakdown[]
  /** Absent from reviewers that predate route telemetry. */
  routing?: PrrRoutingSummary | null
  derived?: PrrDerived | null
}

export interface PrrFindings {
  critical: number
  major: number
  minor: number
  suggestions: number
}

/** One review's Graft routing decision, rolled up across its chunks. */
export interface PrrReviewRoute {
  tier: string
  /** `graft_v2` | `fallback_no_hunks` | `fallback_unavailable` | `fallback_error` */
  source?: string | null
  p_chunk?: number | null
  hunks?: number | null
  cpu_ms?: number | null
  workers?: number | null
  models: string[]
}

export interface PrrReview {
  id: string
  repo: string
  pr: number
  pr_title?: string | null
  pr_url?: string | null
  author?: string | null
  kind?: string | null
  head_sha?: string | null
  ready_at?: string | null
  started_at?: string | null
  finished_at?: string | null
  wait_s?: number | null
  latency_s?: number | null
  cost_usd?: number | null
  tokens_in?: number | null
  tokens_out?: number | null
  tokens_cached?: number | null
  findings?: PrrFindings | null
  status: string
  skip_reason?: string | null
  review_url?: string | null
  /** `v2_a57` | `sol_prod`; null from reviewers that predate it. */
  engine?: string | null
  route?: PrrReviewRoute | null
}

export interface PrReviewerReviewsOut {
  upstream: UpstreamStatus
  problem?: Problem | null
  stale: boolean
  reviews: PrrReview[]
  next_before?: string | null
}

// The backend caches the reviewer ~45 s; a review takes minutes, so this is live enough.
const SUMMARY_MS = 30_000
const FEED_MS = 60_000

export function usePrReviewerSummary(days: number) {
  return useQuery({
    queryKey: ['pr-reviewer', 'summary', days],
    queryFn: () => fetchApi<PrReviewerSummaryOut>(`/pr-reviewer/summary?days=${days}`),
    refetchInterval: SUMMARY_MS,
    staleTime: 15_000,
    placeholderData: keepPreviousData,
  })
}

export interface ReviewsQuery {
  before?: string | null
  repo?: string | null
  status?: string | null
  limit?: number
}

export function usePrReviewerReviews({ before, repo, status, limit = 50 }: ReviewsQuery) {
  const sp = new URLSearchParams({ limit: String(limit) })
  if (before) sp.set('before', before)
  if (repo) sp.set('repo', repo)
  if (status) sp.set('status', status)
  return useQuery({
    queryKey: ['pr-reviewer', 'reviews', before ?? null, repo ?? null, status ?? null, limit],
    queryFn: () => fetchApi<PrReviewerReviewsOut>(`/pr-reviewer/reviews?${sp.toString()}`),
    // Only the newest page moves; older pages are history.
    refetchInterval: before ? false : FEED_MS,
    staleTime: 15_000,
    placeholderData: keepPreviousData,
  })
}
