/**
 * MBS (Merkle Build Service) display helpers. Pure and unit-tested.
 */
import type { MbsNode, MbsScenario, MbsSubmission, MbsTiers } from '@/api/mbs'
import type { Tone } from '@/lib/status'

// ----------------------------------------------------------------- measured numbers

/**
 * Build Ledger measurements (rr-attest/ledger/out/ledger-numbers.json, measured 2026-10-25 on
 * bingo, 1 177-node DAG). Used for every explanatory number on the page; live figures come
 * from the API.
 */
export const MEASURED = {
  measuredAt: '2026-10-25',
  nodes: 1177,
  byKind: { rustc: 1087, 'build-run': 79, clippy: 6, fmt: 2, guard: 1, plan: 1, verus: 1 },
  tokenBytes: 929,
  sigBytes: 302,
  coldRecordS: 351.2,
  coldCargoBuildS: 152,
  /** exp b: one-line change in the leaf crate bingo */
  oneLine: { hits: 1167, frontier: 10, t0Ms: 638, t1Ms: 8.7, t2WallS: 55.72, t2SumS: 154.7, totalS: 56.83, ledgerAfter: 1188 },
  /** exp a: no-op rebase */
  noop: { hits: 1177, frontier: 0, totalS: 0.95 },
  /** exp e: frontend-only change */
  frontendOnly: { frontier: 1, totalS: 0.97 },
  /** exp d: Cargo.lock one-patch change */
  lockChange: { frontier: 36, t2WallS: 84.66 },
  ledgerSize: 1239,
  determinismReexecs: 3,
  attacksRejected: 14,
} as const

// ----------------------------------------------------------------- submission state

const STATE: Record<string, [Tone, string]> = {
  accepted: ['ok', 'Accepted'],
  rejected: ['fail', 'Rejected'],
  verifying: ['run', 'Verifying'],
  needs_frontier: ['wait', 'Awaiting frontier'],
  needs_blobs: ['wait', 'Uploading'],
  error: ['warn', 'Error'],
  superseded: ['skip', 'Superseded'],
}

export function stateInfo(state: string | null | undefined): { tone: Tone; label: string } {
  const hit = STATE[(state ?? '').toLowerCase()]
  if (hit) return { tone: hit[0], label: hit[1] }
  return { tone: 'idle', label: state ? state[0].toUpperCase() + state.slice(1).replace(/_/g, ' ') : 'Unknown' }
}

// ----------------------------------------------------------------- pipeline stations

export type StationId = 'local' | 'token' | 't0' | 't1' | 't2' | 'check' | 'artifact' | 'deploy'

export interface Station {
  id: StationId
  title: string
  caption: string
}

const n = (v: number) => v.toLocaleString('en-US')

/** The eight steps of one MBS verification, left → right (CONTRACT §16 hero). */
export const STATIONS: Station[] = [
  { id: 'local', title: 'Local run', caption: `${n(MEASURED.nodes)} nodes recorded in the amd64 container` },
  { id: 'token', title: 'Signed token', caption: `${MEASURED.tokenBytes} B, signed with your SSH key` },
  { id: 't0', title: 'T0 structure', caption: 'Inputs, flags and checks re-derived' },
  { id: 't1', title: 'T1 ledger', caption: `${n(MEASURED.oneLine.hits)} known nodes in ${MEASURED.oneLine.t1Ms} ms` },
  { id: 't2', title: 'T2 frontier', caption: `${MEASURED.oneLine.frontier} new nodes re-run, jailed` },
  { id: 'check', title: 'Check posted', caption: 'mbs/verify on the PR' },
  { id: 'artifact', title: 'Artifact stored', caption: 'Release binary, by tree' },
  { id: 'deploy', title: 'Deploy pulls', caption: 'The CT installs it, no compile' },
]

/** Which station a verifier tier stops at. */
export function tierStation(tier: string | null | undefined): number {
  const t = (tier ?? '').toUpperCase()
  if (t.startsWith('T0')) return 2
  if (t === 'T1') return 3
  if (t === 'T2' || t === 'UPLOAD') return 4
  return 2
}

export type StationState = 'idle' | 'active' | 'ok' | 'fail' | 'skip'

/**
 * Final station states for a verdict: everything before the rejecting station passed, the
 * rejecting one failed, the rest never ran. An accepted run lights all eight (the artifact
 * station is skipped when the template declares no release).
 */
export function stationsFor(v: { state: string; reject?: { tier: string } | null; release?: unknown }): StationState[] {
  if (v.state === 'accepted') return STATIONS.map((s) => (s.id === 'artifact' || s.id === 'deploy') && !v.release ? 'skip' : 'ok')
  if (v.state === 'rejected' || v.state === 'error') {
    const stop = tierStation(v.reject?.tier)
    return STATIONS.map((_, i) => (i < stop ? 'ok' : i === stop ? 'fail' : 'skip'))
  }
  return STATIONS.map(() => 'idle')
}

/** Per-submission rail captions for the detail page (falls back to the generic caption). */
export function detailNotes(v: MbsSubmission): (string | undefined)[] {
  const t = v.tiers ?? {}
  const t0 = (t.t0a_ms ?? 0) + (t.t0b_ms ?? 0)
  const rejectedAt = v.reject?.tier?.toUpperCase()
  const accepted = v.state === 'accepted'
  const deploy = v.release?.deployable
  return [
    `${count(v.nodes)} nodes recorded`,
    `signed by ${v.signer}`,
    rejectedAt?.startsWith('T0') ? `stopped: ${v.reject?.code}` : t0 ? `structure in ${ms(t0)}` : undefined,
    rejectedAt === 'T1' ? `stopped: ${v.reject?.code}` : t.t1_ms != null ? `${count(v.hits)} hits in ${ms(t.t1_ms)}` : undefined,
    rejectedAt === 'T2'
      ? `stopped: ${v.reject?.code}`
      : t.t2_wall_ms
        ? `${count(v.frontier)} re-run in ${ms(t.t2_wall_ms)}`
        : accepted && !v.frontier
          ? 'nothing new to re-run'
          : undefined,
    accepted ? (v.status?.state ? `${v.status.context} posted` : 'mbs/verify') : undefined,
    accepted ? (v.release ? `${bytes(v.release.size)} binary` : 'no release in this run') : undefined,
    accepted ? (deploy ? 'pulled, no compile' : 'artifact deploy off') : undefined,
  ]
}

/** Stations for a submission still in flight: what passed, and which step is working now. */
export function liveStations(state: string): { states: StationState[]; at: number } {
  const at = state === 'needs_frontier' ? 3 : state === 'needs_blobs' || state === 'verifying' ? 4 : 2
  return { at, states: STATIONS.map((_, i) => (i < at ? 'ok' : i === at ? 'active' : 'idle')) }
}

/** Try it replay: where the token stops and how each station ends (accepted = all eight green). */
export function replayPlan(v: { state: string; reject?: { tier: string } | null }): { stop: number; final: StationState[] } {
  const last = STATIONS.length - 1
  if (v.state === 'accepted') return { stop: last, final: STATIONS.map(() => 'ok') }
  const stop = tierStation(v.reject?.tier)
  return { stop, final: STATIONS.map((_, i) => (i < stop ? 'ok' : i === stop ? 'fail' : 'skip')) }
}

// ----------------------------------------------------------------- Try it scenarios

export const SCENARIOS: Record<MbsScenario, { label: string; attack: string }> = {
  none: {
    label: 'Honest change',
    attack: 'A real one-line edit in bingo, recorded and signed by its author. Nothing is tampered with.',
  },
  forged_output: {
    label: 'Backdoored binary',
    attack: 'The release binary is swapped for a backdoor, and every hash, root and the signature are recomputed to match.',
  },
  claimed_member: {
    label: 'Forged ledger hit',
    attack: 'A node the ledger already knows is given a different output, hoping it passes as a ledger hit.',
  },
  proof_sibling: {
    label: 'Altered Merkle sibling',
    attack: 'One hash in the node list is altered after signing, so the list no longer matches the signed root.',
  },
  wrong_signer: {
    label: 'Someone else signs',
    attack: 'A genuine token re-signed with a key that does not belong to the GitHub user submitting it.',
  },
  missing_check: {
    label: 'Verus check dropped',
    attack: 'The verus:bingo-core node is removed from the DAG, roots and signature recomputed.',
  },
  weaker_clippy: {
    label: 'Weaker clippy',
    attack: 'Clippy ran without -D warnings, and the DAG honestly says so.',
  },
  other_commit: {
    label: 'Token for another commit',
    attack: 'A valid, signed token for one commit is presented for a different commit.',
  },
}

// ----------------------------------------------------------------- reject codes (CONTRACT §19)

const CODES: Record<string, string> = {
  bad_token: 'The token is malformed or not mbs/1.',
  platform_unsupported: 'MBS v1 records only in the linux/amd64 toolchain container. Run `mbs doctor`.',
  repo_not_opted_in: 'The repository is not opted in, or its base branch has no .mbs/pipeline.json.',
  pr_not_opted_in: 'Add the `mbs` label to the PR (`mbs pr optin`).',
  sig_invalid: 'The SSH signature does not verify over the token.',
  sig_unknown_key: 'The signing key is not registered for this GitHub user. Run `mbs keys register`.',
  sig_key_type: 'Security-key (sk-*) signatures are not accepted.',
  signer_mismatch: 'The token was signed by someone other than the submitting GitHub user.',
  head_mismatch: 'The token attests a different commit than the PR head.',
  base_mismatch: 'The PR base branch differs from the token.',
  tree_mismatch: 'The token tree is not the commit’s tree.',
  tree_too_large: 'GitHub truncated the tree listing.',
  template_changed: 'The base branch’s MBS template changed. Re-run `mbs run`.',
  template_unknown_key: 'The pipeline template has an unknown key.',
  pipeline_root: 'The pipeline root does not match the base template and MBS tooling.',
  toolchain_not_allowed: 'The toolchain digests differ from the template.',
  toolchain_drift: 'The verifier’s image produced different toolchain digests.',
  outcome_failing: 'A node failed locally (a build, a check or a test run), so there is nothing to verify.',
  dag_root: 'The node list does not hash to the signed DAG root.',
  key_payload: 'A node’s key does not match its payload.',
  output_payload: 'A node’s output hash does not match its outputs.',
  forbidden_flag: 'A node uses a flag MBS does not allow.',
  inputs: 'A node’s inputs differ from those re-derived from the head tree.',
  cycle: 'The DAG has a cycle.',
  checks_missing: 'A check the base template requires is missing.',
  checks_differ: 'A check differs from the base template.',
  plan: 'The cargo plan was not derived from the head and the base template.',
  release: 'The release artifact’s provenance does not check out.',
  requires_missing: 'A required stage is not covered.',
  unsupported_kind: 'MBS v1 cannot verify this kind of node; keep it in normal CI.',
  tests_missing: 'A test run the base template requires has no test node in the recording.',
  tests_mismatch: 'A test node is not the pass hash of its verified test list under the base template’s run spec.',
  ledger_conflict: 'A node claims an output that contradicts the ledger.',
  blobs_missing: 'Some uploads never arrived.',
  blob_hash: 'An uploaded blob does not hash to its name.',
  t2_mismatch: 'A re-executed node did not reproduce its claimed output.',
  t2_error: 'A node failed to run on the verifier.',
  dispatch_filtered: 'The verifier pipeline was filtered out by Roadrunner.',
  client_outdated: 'The CLI is older than the server. Run `mbs self-update`.',
  superseded: 'A newer submission for the same PR head replaced this one.',
}

export function codeHelp(code: string | null | undefined): string | null {
  return code ? (CODES[code] ?? null) : null
}

// ----------------------------------------------------------------- formatting

export function count(v: number | null | undefined): string {
  return v == null || Number.isNaN(v) ? '—' : Math.round(v).toLocaleString('en-US')
}

export function bytes(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '—'
  if (v < 1024) return `${v} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let x = v / 1024
  let i = 0
  while (x >= 1024 && i < units.length - 1) {
    x /= 1024
    i++
  }
  return `${x < 10 ? x.toFixed(1) : Math.round(x)} ${units[i]}`
}

/** 12 hex chars, the length MBS shows everywhere (keys, roots, shas). */
export const hex12 = (h: string | null | undefined) => (h ? h.slice(0, 12) : '—')

/** "bingo #57" / "bingo @ main" */
export function refLabel(s: { pr?: number | null; ref?: string | null }): string {
  if (s.pr != null) return `#${s.pr}`
  return s.ref ? `@ ${s.ref}` : '—'
}

export const repoShortName = (repo: string) => repo.split('/').pop() ?? repo

export function prUrl(repo: string, pr?: number | null): string | null {
  return pr != null ? `https://github.com/${repo}/pull/${pr}` : null
}

export const commitUrl = (repo: string, sha: string) => `https://github.com/${repo}/commit/${sha}`

/** Milliseconds as "9 ms", "0.64 s", "56 s", "1m 25s". */
export function ms(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '—'
  if (v < 1) return `${v.toFixed(1)} ms`
  if (v < 1000) return `${v < 10 ? v.toFixed(1).replace(/\.0$/, '') : Math.round(v)} ms`
  const s = v / 1000
  if (s < 10) return `${s.toFixed(2).replace(/0$/, '')} s`
  const t = Math.round(s) // round once, so 239.7 s reads "4m", never "3m 60s"
  if (t < 60) return `${t} s`
  const m = Math.floor(t / 60)
  const r = t % 60
  return r ? `${m}m ${r}s` : `${m}m`
}

/** T2's remaining-time label: "≈ 4m 20s left", "3m over estimate", or "about done" right at the estimate. */
export function etaLabel(estMs: number | null | undefined, elapsedMs: number | null | undefined): string | null {
  if (estMs == null || elapsedMs == null) return null
  const left = estMs - elapsedMs
  if (left >= 1000) return `≈ ${ms(left)} left`
  return -left >= 1000 ? `${ms(-left)} over estimate` : 'about done'
}

// ----------------------------------------------------------------- tier timeline

export interface TierSegment {
  key: 't0a' | 't1' | 't0b' | 'upload' | 't2'
  label: string
  what: string
  ms: number
}

/** The sequential tiers of one verification, in the order they run. Missing tiers drop out. */
export function tierSegments(t: MbsTiers | null | undefined): TierSegment[] {
  if (!t) return []
  const all: TierSegment[] = [
    { key: 't0a', label: 'T0a', what: 'token + GitHub checks', ms: t.t0a_ms ?? NaN },
    { key: 't1', label: 'T1', what: 'ledger lookups', ms: t.t1_ms ?? NaN },
    { key: 't0b', label: 'T0b', what: 'structure of every node', ms: t.t0b_ms ?? NaN },
    { key: 'upload', label: 'Upload', what: 'frontier blobs', ms: t.upload_ms ?? NaN },
    { key: 't2', label: 'T2', what: 're-execution (wall)', ms: t.t2_wall_ms ?? NaN },
  ]
  return all.filter((s) => Number.isFinite(s.ms) && s.ms >= 0)
}

// ----------------------------------------------------------------- tests

/** How cicd knows a submission's tests pass: every run re-run on T2, every run a ledger hit, or a mix. */
export function testsProof(t: NonNullable<MbsSubmission['tests']>): string {
  const p = t.runs.map((r) => r.test_proof)
  if (p.length && p.every((x) => x === 't2')) return 're-run on T2'
  if (p.length && p.every((x) => x === 'ledger')) return 'all ledger hits'
  const n = t.runs.filter((r) => r.test_proof === 't2').length
  return p.length ? `${count(n)} of ${count(p.length)} runs re-run on T2` : 'verified'
}

// ----------------------------------------------------------------- frontier map

/** Order inside a kind group: trouble first, then new nodes, then ledger hits. */
const ST_ORDER: Record<string, number> = { mismatch: 0, error: 1, frontier: 2, ok: 2, hit: 3 }

export type NodeClass = 'hit' | 'new' | 'mismatch' | 'error'

export function nodeClass(st: string): NodeClass {
  if (st === 'hit') return 'hit'
  if (st === 'mismatch') return 'mismatch'
  if (st === 'error') return 'error'
  return 'new'
}

export interface KindGroup {
  kind: string
  nodes: MbsNode[]
  counts: Record<NodeClass, number>
}

export const KIND_ORDER = ['rustc', 'clippy', 'build-run', 'fmt', 'guard', 'verus', 'plan']

export function groupNodes(nodes: MbsNode[], kinds?: string[]): KindGroup[] {
  const order = [...(kinds?.length ? kinds : KIND_ORDER)]
  const by = new Map<string, MbsNode[]>()
  for (const nd of nodes) {
    if (!by.has(nd.kind)) by.set(nd.kind, [])
    by.get(nd.kind)!.push(nd)
    if (!order.includes(nd.kind)) order.push(nd.kind)
  }
  const out: KindGroup[] = []
  for (const kind of order) {
    const list = by.get(kind)
    if (!list?.length) continue
    const sorted = [...list].sort((a, b) => (ST_ORDER[a.st] ?? 2) - (ST_ORDER[b.st] ?? 2) || (b.secs ?? 0) - (a.secs ?? 0))
    const counts: Record<NodeClass, number> = { hit: 0, new: 0, mismatch: 0, error: 0 }
    for (const nd of sorted) counts[nodeClass(nd.st)]++
    out.push({ kind, nodes: sorted, counts })
  }
  return out
}

export function totals(groups: KindGroup[]): Record<NodeClass, number> {
  const t: Record<NodeClass, number> = { hit: 0, new: 0, mismatch: 0, error: 0 }
  for (const g of groups) for (const k of Object.keys(t) as NodeClass[]) t[k] += g.counts[k]
  return t
}

// ----------------------------------------------------------------- setup prompt

/** First `lines` lines of the setup prompt, for the preview block. */
export function promptPreview(prompt: string | null | undefined, lines = 8): string {
  return (prompt ?? '').split('\n').slice(0, lines).join('\n')
}

/** The native `mbs` (Exowatt-Labs/mbs: dashboard, setup, watch; run/submit pass through to the recorder). */
export const INSTALL_MBS = "gh api repos/Exowatt-Labs/mbs/contents/install.sh -H 'Accept: application/vnd.github.raw' | sh"

/** Python-only fallback: the recorder zipapp straight from cicd (never replaces a native mbs; runs `mbs setup`). */
export const INSTALL_CMD =
  'curl -fsSL -H "Authorization: Bearer $(gh auth token)" https://cicd.apps.exowatt.com/api/mbs/v1/cli/install.sh | MBS_FORCE_PYZ=1 sh'

export const REGISTER_CMD = 'mbs keys register'
