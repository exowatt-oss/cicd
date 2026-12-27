/**
 * MBS (Merkle Build Service) API — types mirror CONTRACT §21.3 (backend `app/mbs/schemas.py`)
 * plus the shapes recorded in CONTRACT-CHANGES.md (signing keys, STH history, /try/token,
 * /nodes/{key}). Every call goes to `/api/mbs/v1/*`.
 *
 * Local development without the backend: `VITE_MBS_FIXTURES=1 npm run dev` answers from
 * `lib/mbsFixtures.ts` (the same shapes, Build Ledger measurements). The branch is compiled out
 * of production builds.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { ApiError, fetchApi } from './client'

// ----------------------------------------------------------------- shapes

export type MbsState =
  | 'needs_frontier'
  | 'needs_blobs'
  | 'verifying'
  | 'accepted'
  | 'rejected'
  | 'error'
  | 'superseded'

export type MbsTier = 'T0' | 'T0a' | 'T0b' | 'T1' | 'T2' | 'upload'

export interface MbsLogHead {
  size: number
  root: string
  timestamp?: string | null
}

export interface MbsTotals {
  submissions: number
  accepted: number
  rejected: number
  nodes_hit: number
  nodes_reexecuted: number
  hit_rate?: number | null
}

export interface MbsSubmissionSummary {
  id: string
  repo: string
  pr?: number | null
  ref?: string | null
  head: string
  signer: string
  state: MbsState | string
  nodes: number
  hits: number
  frontier: number
  t2_wall_ms?: number | null
  created_at: string
  finished_at?: string | null
  demo?: boolean
}

export interface MbsOverview {
  log: MbsLogHead
  totals: MbsTotals
  median_verify_s?: number | null
  recent: MbsSubmissionSummary[]
  repos_enabled: number
  demo?: boolean
}

export interface MbsTiers {
  t0a_ms?: number | null
  t1_ms?: number | null
  t0b_ms?: number | null
  upload_ms?: number | null
  t2_wall_ms?: number | null
  t2_sum_ms?: number | null
  total_ms?: number | null
}

export interface MbsReject {
  tier: MbsTier | string
  code: string
  message: string
  /** Plain-words explanation (CONTRACT-CHANGES C8); older servers omit these. */
  title?: string | null
  fix?: string | null
  cmd?: string | null
  /** t2_mismatch: the node that did not reproduce and the outputs that differed. */
  node?: string | null
  files?: string[] | null
}

export interface MbsRelease {
  sha256: string
  size: number
  path: string
  deployable: boolean
}

export interface MbsSlowNode {
  name: string
  kind: string
  secs: number
}

export interface MbsStep {
  tier: MbsTier | string
  ok: boolean
  ms?: number | null
  detail?: string | null
  /** True when the tier was simulated from recorded timings (demo T2). */
  simulated?: boolean
}

/** One test run of the base template: WHICH tests must pass is fixed by cicd (base template + verified test list);
 *  THAT they pass is proven like every node: a ledger hit, or T2 re-running the test node on cicd's machines. */
export interface MbsTestRun {
  name: string
  package: string
  target: string
  expected: number
  passed: number
  ignored: number
  repeat: number
  concurrency: number
  services: string[]
  /** testlist node key: its list is proven by T2 re-execution or a ledger hit */
  testlist: string
  /** test node key: its pass is proven by T2 re-running it or a ledger hit */
  test: string
  /** run spec hash, re-derived from the base template */
  spec: string
  testlist_proof?: 'ledger' | 't2' | null
  test_proof?: 'ledger' | 't2' | null
  names: string[]
  names_truncated: boolean
}

export interface MbsTests {
  runs: MbsTestRun[]
  expected: number
  /** the submission's claim until it is accepted */
  passed: number
  /** Merkle root over the test nodes' (key, output) pairs */
  root: string
}

export interface MbsSubmission extends MbsSubmissionSummary {
  tree: string
  base_ref: string
  base_commit: string
  pipeline_root?: string | null
  tiers?: MbsTiers | null
  upload_bytes?: number | null
  reject?: MbsReject | null
  release?: MbsRelease | null
  sth?: MbsLogHead | null
  status?: { context: string; state: string | null; url?: string | null } | null
  woodpecker?: { number: number; url?: string | null } | null
  slowest?: MbsSlowNode[]
  tests?: MbsTests | null
  steps?: MbsStep[]
  demo?: boolean
}

export type MbsNodeState = 'hit' | 'frontier' | 'ok' | 'mismatch' | 'error'

export interface MbsNode {
  /** key[:12] */
  k: string
  name: string
  kind: string
  st: MbsNodeState | string
  secs?: number | null
}

export interface MbsNodes {
  kinds: string[]
  nodes: MbsNode[]
}

export interface MbsRepoStats {
  submissions_30d?: number
  accepted_30d?: number
}

export interface MbsRepo {
  repo: string
  enabled: boolean
  base_branch: string
  artifact_deploy: boolean
  has_template: boolean
  updated_by?: string | null
  updated_at?: string | null
  stats?: MbsRepoStats | null
}

export interface MbsSkill {
  skill_md: string
  setup_prompt: string
  install_cmd?: string | null
}

export interface MbsMe {
  admin: boolean
  email?: string | null
  /** The GitHub login linked to this session (token, or the e-mail the CLI reported). */
  login?: string | null
}

export type MbsSetupStepId = 'cli' | 'key' | 'repo' | 'submit' | 'accepted'

export interface MbsSetupStep {
  id: MbsSetupStepId
  done: boolean
  at?: string | null
  detail?: string | null
  /** submission id for submit / accepted */
  ref?: string | null
}

export interface MbsSetup {
  login: string | null
  linked: 'token' | 'email' | 'param' | null
  steps: MbsSetupStep[]
  done: number
  total: number
  repos: string[]
  latest?: MbsSubmissionSummary | null
}

export type MbsStageId = 't0a' | 't1' | 't0b' | 'upload' | 't2' | 'ledger'
export type MbsStageState = 'done' | 'active' | 'pending' | 'failed' | 'skipped'

export interface MbsStage {
  id: MbsStageId
  state: MbsStageState
  ms?: number | null
}

export interface MbsT2Progress {
  total: number
  done: number | null
  ok: number | null
  failed: number | null
  job: 'queued' | 'running' | 'done' | 'failed' | null
  attempt: number | null
  started_at: string | null
  elapsed_ms: number | null
  est_ms: number | null
  eta_ms: number | null
  parallel: number
  expected_slowest: MbsSlowNode[]
  pipeline: { number: number; url?: string | null } | null
}

export interface MbsProgress {
  id: string
  state: MbsState | string
  terminal: boolean
  now: string
  elapsed_ms: number | null
  stages: MbsStage[]
  t2: MbsT2Progress | null
}

/** One Roadrunner pipeline as recorded: seconds of its CI workflows (or of its deploy). */
export interface MbsRrRun {
  number: number
  event?: string | null
  commit?: string | null
  secs: number
  steps: { name: string; secs?: number | null }[]
  url?: string | null
  at?: string | null
}

/** Median of `n` recorded runs (p90 once n >= 5). */
export interface MbsSpread {
  n: number
  median_s: number
  p90_s?: number | null
  runs: number[]
}

/** One node kind of a run's DAG priced from scratch (CONTRACT-CHANGES C10). */
export interface MbsWorkKind {
  kind: string
  boxes: number
  /** Boxes with a recorded T2 duration. */
  timed: number
  /** Sum of those durations: every box of this kind once, from scratch. */
  secs: number
  rerun: number
  rerun_secs: number
  /** The developer machine's recorded seconds (emulated amd64 on arm64 is slower): a caveat only. */
  local_secs?: number | null
}

/** Which submission verified the ledger boxes a run used. */
export interface MbsWorkOrigin {
  submission: string
  repo: string
  pr?: number | null
  ref?: string | null
  signer?: string | null
  at?: string | null
  boxes: number
}

/** C10: the run's cold cost (Σ each box's recorded T2 seconds) and what this run re-ran. */
export interface MbsWork {
  boxes: number
  timed: number
  secs: number
  rerun: number
  rerun_secs: number
  local_secs?: number | null
  kinds: MbsWorkKind[]
  origins: MbsWorkOrigin[]
}

/** `GET /submissions/{id}/savings` (CONTRACT-CHANGES C9, C10): Roadrunner's recorded durations around one run. */
export interface MbsSavings {
  submission: string
  repo: string
  available: boolean
  problem?: string | null
  since?: string | null
  ci: { mbs?: MbsRrRun | null; full?: MbsRrRun | null; typical?: MbsSpread | null }
  deploy: {
    this?: MbsRrRun | null
    pulled?: boolean | null
    compile?: MbsSpread | null
    pull?: MbsSpread | null
    /** Successful deploys in the history window read (`days` long, ending now). */
    cadence?: { deploys: number; days: number } | null
  }
  full_rebuild?: { submission: string; nodes: number; t2_wall_ms?: number | null; t2_sum_ms?: number | null } | null
  work?: MbsWork | null
}

export interface MbsKey {
  id: string
  login: string
  key_type: string
  fingerprint: string
  title?: string | null
  source: 'mbs' | 'github' | string
  created_at?: string | null
  revoked_at?: string | null
  can_revoke: boolean
}

export interface MbsKeys {
  login?: string | null
  admin?: boolean
  keys: MbsKey[]
  register_cmd?: string | null
}

export interface MbsLeaf {
  i: number
  key: string
  out: string
  kind: string
  repo: string
  submission: string
  at: string
}

export interface MbsLedgerNode {
  key: string
  out: string
  idx: number
  kind: string
  name: string
  repo: string
  appended_at?: string | null
  body?: Record<string, unknown> | null
  submissions: { id: string; repo: string; pr?: number | null; ref?: string | null; st: string }[]
}

export interface MbsProof {
  size: number
  root: string
  indices: number[]
  leaves: [string, string][]
  proof: string[]
  /** requested keys that are not in the ledger at `size` */
  missing?: string[]
}

export interface MbsTryCheck {
  name: string
  ok: boolean
  code?: string | null
  message: string
}

export interface MbsTryResult {
  ok: boolean
  checks: MbsTryCheck[]
}

export const DEMO_SCENARIOS = [
  'none',
  'forged_output',
  'claimed_member',
  'proof_sibling',
  'wrong_signer',
  'missing_check',
  'weaker_clippy',
  'other_commit',
] as const
export type MbsScenario = (typeof DEMO_SCENARIOS)[number]

// ----------------------------------------------------------------- transport

const BASE = '/mbs/v1'

type Init = { method?: string; body?: unknown }

/** One door for every MBS call; fixtures only in a `VITE_MBS_FIXTURES=1` dev build. */
export async function mbsFetch<T>(path: string, init: Init = {}): Promise<T> {
  if (import.meta.env.VITE_MBS_FIXTURES === '1') {
    const { fixtureFetch } = await import('@/lib/mbsFixtures')
    return fixtureFetch<T>(path, init)
  }
  return fetchApi<T>(`${BASE}${path}`, init)
}

/** `[...]` or `{items: [...]}` — the list endpoints accept either. */
function asList<T>(v: unknown): T[] {
  if (Array.isArray(v)) return v as T[]
  if (v && typeof v === 'object') {
    const o = v as Record<string, unknown>
    for (const k of ['items', 'submissions', 'heads', 'leaves', 'repos']) if (Array.isArray(o[k])) return o[k] as T[]
  }
  return []
}

export const isNotFound = (e: unknown) => e instanceof ApiError && e.status === 404
export const isForbidden = (e: unknown) => e instanceof ApiError && e.status === 403

/** The reject/error code inside an MBS error body, if any. */
export function errorCode(e: unknown): string | null {
  if (!(e instanceof ApiError)) return null
  const d = (e.body as { detail?: unknown } | null)?.detail
  return d && typeof d === 'object' && 'error' in d ? String((d as { error: unknown }).error) : null
}

const TERMINAL = new Set(['accepted', 'rejected', 'error', 'superseded'])
export const isTerminal = (s?: string | null) => !!s && TERMINAL.has(s)

const LIVE_MS = 3_000
const CALM_MS = 10_000

// Don't hammer a backend that isn't deployed yet (404) or refuses us (403).
const retryUnlessClientError = (n: number, e: unknown) =>
  !(e instanceof ApiError && e.status >= 400 && e.status < 500) && n < 2

// ----------------------------------------------------------------- reads

export function useMbsOverview() {
  return useQuery({
    queryKey: ['mbs', 'overview'],
    queryFn: () => mbsFetch<MbsOverview>('/overview'),
    refetchInterval: CALM_MS,
    retry: retryUnlessClientError,
  })
}

export interface SubmissionFilter {
  repo?: string | null
  state?: string | null
  signer?: string | null
  before?: string | null
  limit?: number
  enabled?: boolean
}

function qs(params: Record<string, string | number | null | undefined>): string {
  const u = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) if (v != null && v !== '') u.set(k, String(v))
  const s = u.toString()
  return s ? `?${s}` : ''
}

export function useMbsSubmissions(f: SubmissionFilter) {
  return useQuery({
    queryKey: ['mbs', 'submissions', { ...f, enabled: undefined }],
    queryFn: async () =>
      asList<MbsSubmissionSummary>(
        await mbsFetch<unknown>(
          `/submissions${qs({ repo: f.repo, state: f.state, signer: f.signer, before: f.before, limit: f.limit ?? 50 })}`,
        ),
      ),
    enabled: f.enabled ?? true,
    placeholderData: keepPreviousData,
    refetchInterval: (q) => (q.state.data?.some((s) => !isTerminal(s.state)) ? LIVE_MS : CALM_MS),
    retry: retryUnlessClientError,
  })
}

export function useMbsSubmission(id: string | undefined) {
  return useQuery({
    queryKey: ['mbs', 'submission', id],
    queryFn: () => mbsFetch<MbsSubmission>(`/submissions/${encodeURIComponent(id!)}`),
    enabled: !!id,
    refetchInterval: (q) => (q.state.data && isTerminal(q.state.data.state) ? false : LIVE_MS),
    retry: retryUnlessClientError,
  })
}

export function useMbsSubmissionNodes(id: string | undefined, state?: string | null) {
  return useQuery({
    queryKey: ['mbs', 'submission-nodes', id, isTerminal(state) ? 'final' : 'live'],
    queryFn: () => mbsFetch<MbsNodes>(`/submissions/${encodeURIComponent(id!)}/nodes`),
    enabled: !!id,
    staleTime: isTerminal(state) ? Infinity : 0,
    refetchInterval: state && !isTerminal(state) ? LIVE_MS : false,
    retry: retryUnlessClientError,
  })
}

/** Live stage/T2 progress while a submission is in flight; one last read once it is terminal. */
export function useMbsProgress(id: string | undefined, state?: string | null) {
  return useQuery({
    queryKey: ['mbs', 'progress', id],
    queryFn: () => mbsFetch<MbsProgress>(`/submissions/${encodeURIComponent(id!)}/progress`),
    enabled: !!id,
    refetchInterval: (q) => (q.state.data?.terminal || isTerminal(state) ? false : 2_000),
    retry: retryUnlessClientError,
  })
}

/** Time saved by one run, from Roadrunner's recorded durations (null when the server predates it). */
export function useMbsSavings(id: string | undefined) {
  return useQuery({
    queryKey: ['mbs', 'savings', id],
    queryFn: async () => {
      try {
        return await mbsFetch<MbsSavings>(`/submissions/${encodeURIComponent(id!)}/savings`)
      } catch (e) {
        if (isNotFound(e)) return null
        throw e
      }
    },
    enabled: !!id,
    staleTime: 60_000,
    retry: retryUnlessClientError,
  })
}

/** The "Get started" checklist for the signed-in user (null when the server predates it). */
export function useMbsSetup() {
  return useQuery({
    queryKey: ['mbs', 'setup'],
    queryFn: async () => {
      try {
        return await mbsFetch<MbsSetup>('/me/setup')
      } catch (e) {
        if (e instanceof ApiError && (e.status === 404 || e.status === 403)) return null
        throw e
      }
    },
    refetchInterval: (q) => (q.state.data && q.state.data.done < q.state.data.total ? 10_000 : 60_000),
    retry: retryUnlessClientError,
  })
}

export function useMbsRepos() {
  return useQuery({
    queryKey: ['mbs', 'repos'],
    queryFn: async () => asList<MbsRepo>(await mbsFetch<unknown>('/repos')),
    refetchInterval: 30_000,
    retry: retryUnlessClientError,
  })
}

export function useMbsMe() {
  return useQuery({
    queryKey: ['mbs', 'me'],
    queryFn: async () => {
      try {
        return await mbsFetch<MbsMe>('/me/mbs')
      } catch (e) {
        if (e instanceof ApiError && (e.status === 404 || e.status === 403)) return { admin: false } as MbsMe
        throw e
      }
    },
    staleTime: 60_000,
    retry: retryUnlessClientError,
  })
}

export function useMbsSkill() {
  return useQuery({
    queryKey: ['mbs', 'skill'],
    queryFn: () => mbsFetch<MbsSkill>('/skill'),
    staleTime: 5 * 60_000,
    retry: retryUnlessClientError,
  })
}

export function useMbsKeys() {
  return useQuery({
    queryKey: ['mbs', 'keys'],
    queryFn: () => mbsFetch<MbsKeys>('/keys'),
    staleTime: 15_000,
    retry: retryUnlessClientError,
  })
}

export function useMbsLog() {
  return useQuery({
    queryKey: ['mbs', 'log'],
    queryFn: () => mbsFetch<MbsLogHead>('/log'),
    refetchInterval: CALM_MS,
    retry: retryUnlessClientError,
  })
}

export function useMbsLogHeads(limit = 50) {
  return useQuery({
    queryKey: ['mbs', 'log-heads', limit],
    queryFn: async () => asList<MbsLogHead>(await mbsFetch<unknown>(`/log/heads${qs({ limit })}`)),
    refetchInterval: CALM_MS,
    retry: retryUnlessClientError,
  })
}

export function useMbsLeaves(start: number | null, limit: number) {
  return useQuery({
    queryKey: ['mbs', 'leaves', start, limit],
    queryFn: async () => asList<MbsLeaf>(await mbsFetch<unknown>(`/log/leaves${qs({ start: start ?? 0, limit })}`)),
    enabled: start != null,
    placeholderData: keepPreviousData,
    retry: retryUnlessClientError,
  })
}

export function useMbsNode(key: string | null) {
  return useQuery({
    queryKey: ['mbs', 'node', key],
    queryFn: () => mbsFetch<MbsLedgerNode>(`/nodes/${encodeURIComponent(key!)}`),
    enabled: !!key,
    retry: retryUnlessClientError,
  })
}

export const fetchLeaves = async (start: number, limit: number) =>
  asList<MbsLeaf>(await mbsFetch<unknown>(`/log/leaves${qs({ start, limit })}`))

export const fetchProof = (keys: string[], size?: number | null) =>
  mbsFetch<MbsProof>(`/log/proof${qs({ keys: keys.join(','), size })}`)

// ----------------------------------------------------------------- writes

export function useSetRepo() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ repo, ...body }: { repo: string; enabled: boolean; base_branch: string; artifact_deploy: boolean }) =>
      mbsFetch<MbsRepo>(`/repos/${repo.split('/').map(encodeURIComponent).join('/')}`, { method: 'PUT', body }),
    onSettled: () => void qc.invalidateQueries({ queryKey: ['mbs'] }),
  })
}

export function useRevokeKey() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => mbsFetch<void>(`/keys/${encodeURIComponent(id)}`, { method: 'DELETE' }),
    onSettled: () => void qc.invalidateQueries({ queryKey: ['mbs', 'keys'] }),
  })
}

export function useDemoVerify() {
  return useMutation({
    mutationFn: (tamper: MbsScenario) => mbsFetch<MbsSubmission>('/demo/verify', { method: 'POST', body: { tamper } }),
  })
}

export function useTryToken() {
  return useMutation({
    mutationFn: (b: { token_json: string; sig: string }) => mbsFetch<MbsTryResult>('/try/token', { method: 'POST', body: b }),
  })
}
