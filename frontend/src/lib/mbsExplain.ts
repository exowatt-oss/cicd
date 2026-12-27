/**
 * "How it works" v2 (MBS, Merkle Build Service): the pure parts behind the why / box / tree / faster /
 * time-saved chapters. Every number comes from the API — a submission, its nodes, a ledger node body,
 * the ledger heads and `/savings` (CONTRACT-CHANGES C9, C10). Nothing here models a duration; the one
 * projection (`weekly`) is labelled ESTIMATED by the UI and carries its formula.
 */
import type { MbsLedgerNode, MbsLogHead, MbsNode, MbsSavings, MbsSubmission, MbsSubmissionSummary, MbsWork, MbsWorkOrigin } from '@/api/mbs'
import { count, repoShortName } from '@/lib/mbs'

import { skippedSteps, type Basis } from './mbsStory'

// ----------------------------------------------------------------- the box shown up close

/**
 * The box the slides zoom into: `rustc:bingo_core` as PR #64 re-ran it (ledger leaf 1216). It has
 * every kind of input (source, upstream outputs, toolchain, command + env), unlike a proof or a lint.
 */
export const FEATURED_BOX = '813c32fc73a1e60a97f21258c9b63ba23be2ef47617aaa0ed46a12afbe1bd62b'

// ----------------------------------------------------------------- kinds and stages

export type StageId = 'compile' | 'build' | 'lint' | 'proofs' | 'tests' | 'plan' | 'other'

export interface Stage {
  id: StageId
  label: string
  /** What the stage does, in a few plain words. */
  plain: string
  kinds: string[]
}

/** How a run's node kinds map to the stages people know. `build-run` is a crate's build.rs, not linking. */
export const STAGES: Stage[] = [
  { id: 'compile', label: 'Compile', plain: 'every crate, debug and release', kinds: ['rustc'] },
  { id: 'build', label: 'Build scripts', plain: 'each crate’s build.rs', kinds: ['build-run'] },
  { id: 'lint', label: 'Lint', plain: 'clippy, rustfmt, no‑python guard', kinds: ['clippy', 'fmt', 'guard'] },
  { id: 'proofs', label: 'Proofs', plain: 'Verus proves the core crate', kinds: ['verus'] },
  { id: 'tests', label: 'Tests', plain: 'list the tests, then run them', kinds: ['testlist', 'test'] },
  { id: 'plan', label: 'Plan', plain: 'list the build steps', kinds: ['plan'] },
]

export interface KindInfo {
  /** One plain line: what one box of this kind does. */
  does: string
  stage: StageId
}

export const KINDS: Record<string, KindInfo> = {
  rustc: { does: 'Compile one crate', stage: 'compile' },
  'build-run': { does: 'Run one crate’s build script', stage: 'build' },
  clippy: { does: 'Lint one crate', stage: 'lint' },
  fmt: { does: 'Check the formatting', stage: 'lint' },
  guard: { does: 'Check no Python is tracked', stage: 'lint' },
  verus: { does: 'Prove the core crate correct', stage: 'proofs' },
  testlist: { does: 'List the tests that must pass', stage: 'tests' },
  test: { does: 'Run those tests', stage: 'tests' },
  plan: { does: 'Work out every build step', stage: 'plan' },
}

/** The test kinds: a run of the template's tests is a `testlist` box plus a `test` box. */
export const TEST_KINDS = ['testlist', 'test']

export const kindInfo = (k: string): KindInfo => KINDS[k] ?? { does: k, stage: 'other' }

export interface StageWork {
  id: StageId
  label: string
  plain: string
  boxes: number
  timed: number
  /** Every box of the stage once, from scratch: Σ recorded T2 seconds. */
  secs: number
  rerun: number
  rerunSecs: number
}

export interface WorkView {
  stages: StageWork[]
  total: { boxes: number; timed: number; secs: number; rerun: number; rerunSecs: number }
  /** Share of the cold cost this run did not have to redo (0–1). */
  reused: number
  /** Some boxes had no recorded duration: the totals are a floor. */
  partial: boolean
}

/** `savings.work` by stage, in the fixed stage order; kinds the page does not know go to "Other". */
export function stageWork(w: MbsWork | null | undefined): WorkView | null {
  if (!w || !w.boxes) return null
  const by = new Map<StageId, StageWork>()
  for (const k of w.kinds) {
    const id = kindInfo(k.kind).stage
    const st = STAGES.find((s) => s.id === id)
    const cur = by.get(id) ?? { id, label: st?.label ?? 'Other', plain: st?.plain ?? k.kind, boxes: 0, timed: 0, secs: 0, rerun: 0, rerunSecs: 0 }
    cur.boxes += k.boxes
    cur.timed += k.timed
    cur.secs += k.secs
    cur.rerun += k.rerun
    cur.rerunSecs += k.rerun_secs
    by.set(id, cur)
  }
  const order: StageId[] = [...STAGES.map((s) => s.id), 'other']
  const stages = order.flatMap((id) => (by.has(id) ? [by.get(id)!] : []))
  return {
    stages,
    total: { boxes: w.boxes, timed: w.timed, secs: w.secs, rerun: w.rerun, rerunSecs: w.rerun_secs },
    reused: w.secs > 0 ? Math.max(0, Math.min(1, (w.secs - w.rerun_secs) / w.secs)) : 0,
    partial: w.timed < w.boxes,
  }
}

// ----------------------------------------------------------------- one box, up close

export interface BoxParts {
  key: string
  out: string
  name: string
  kind: string
  idx: number
  /** Git object ids of the source paths the box reads (files and folders). */
  sources: { path: string; id: string }[]
  /** The workspace layout (every Cargo.toml) is an input too. */
  layout: boolean
  /** Upstream boxes' outputs, one entry per crate (its .rlib/.rmeta hashes). */
  deps: { crate: string; files: number; hash: string }[]
  toolchain: string | null
  tool: string | null
  args: string[]
  env: number
  outputs: { path: string; sha: string }[]
  summary: string | null
  secsLocal: number | null
}

const DEP_FILE = /lib([A-Za-z0-9_]+)-[0-9a-f]+\.(rlib|rmeta|so|dylib|a)$/

const str = (v: unknown): string | null => (typeof v === 'string' && v ? v : null)

/** A ledger node body (`GET /nodes/{key}`) as the four kinds of input, the command and the output. */
export function boxParts(n: MbsLedgerNode | null | undefined): BoxParts | null {
  if (!n?.body || typeof n.body !== 'object') return null
  const b = n.body as Record<string, unknown>
  const inputs = Array.isArray(b.inputs) ? (b.inputs as Record<string, unknown>[]) : []
  const sources: BoxParts['sources'] = []
  const deps = new Map<string, { crate: string; files: number; hash: string }>()
  let layout = false
  for (const i of inputs) {
    if (i?.t === 'git') sources.push({ path: str(i.path) ?? '.', id: str(i.id) ?? '' })
    else if (i?.t === 'ws-skeleton') layout = true
    else if (i?.t === 'file') {
      const path = str(i.path) ?? ''
      const m = path.match(DEP_FILE)
      const crate = m ? m[1] : path.split('/').pop() || path
      const cur = deps.get(crate)
      if (cur) cur.files += 1
      else deps.set(crate, { crate, files: 1, hash: str(i.sha) ?? '' })
    }
  }
  const cmd = (b.cmd && typeof b.cmd === 'object' ? b.cmd : {}) as Record<string, unknown>
  const env = cmd.env && typeof cmd.env === 'object' ? Object.keys(cmd.env as object).length : 0
  const outs = b.outputs && typeof b.outputs === 'object' ? Object.entries(b.outputs as Record<string, unknown>) : []
  const local = typeof b.secs_local === 'number' ? b.secs_local : null
  return {
    key: n.key,
    out: n.out,
    name: n.name,
    kind: n.kind,
    idx: n.idx,
    sources,
    layout,
    deps: [...deps.values()],
    toolchain: str(b.toolchain),
    tool: str(cmd.tool),
    args: Array.isArray(cmd.args) ? cmd.args.filter((a): a is string => typeof a === 'string') : [],
    env,
    outputs: outs.map(([path, sha]) => ({ path: path.split('/').pop() || path, sha: String(sha ?? '') })),
    summary: str(b.summary),
    secsLocal: local,
  }
}

/** "rustc --crate-name bingo_core --edition=2024 crates/bingo-core/src/lib.rs" (the first words of the command). */
export function shortCommand(p: Pick<BoxParts, 'tool' | 'args'>, words = 4): string {
  const head = p.args.slice(0, words).join(' ')
  return [p.tool ?? '', head].filter(Boolean).join(' ')
}

// ----------------------------------------------------------------- the Merkle drawing

export interface MNode {
  level: number
  i: number
  /** Its hash changed because a box below it changed. */
  changed: boolean
}

/**
 * The levels of a hash tree over `leaves` boxes, pairing neighbours (an odd one is carried up),
 * with every node above a changed leaf marked. Level 0 = the boxes; the last level = the root.
 */
export function merkleLevels(leaves: number, changed: number[] = []): MNode[][] {
  const n = Math.max(1, Math.floor(leaves))
  const set = new Set(changed.filter((c) => c >= 0 && c < n))
  let level: MNode[] = Array.from({ length: n }, (_, i) => ({ level: 0, i, changed: set.has(i) }))
  const out: MNode[][] = [level]
  while (level.length > 1) {
    const up: MNode[] = []
    for (let i = 0; i < level.length; i += 2) {
      const a = level[i]
      const b = level[i + 1]
      up.push({ level: out.length, i: up.length, changed: a.changed || !!b?.changed })
    }
    out.push(up)
    level = up
  }
  return out
}

/** Pairing levels from `n` boxes to one root (1 184 → 11). */
export function treeDepth(n: number): number {
  return n > 1 ? Math.ceil(Math.log2(n)) : 0
}

// ----------------------------------------------------------------- runs over time

export interface RunPoint {
  id: string
  /** "First run", "PR #61", "main". */
  label: string
  repo: string
  nodes: number
  hits: number
  frontier: number
  t2Ms: number | null
  /** Ledger size right after this run (from the signed heads). */
  ledger: number | null
  at: string
}

const runLabel = (s: Pick<MbsSubmissionSummary, 'pr' | 'ref'>) => (s.pr != null ? `PR #${s.pr}` : (s.ref ?? 'branch'))

/** The repo's accepted runs, oldest first, with what each re-ran and the ledger size after it. */
export function runHistory(subs: MbsSubmissionSummary[] | null | undefined, heads: MbsLogHead[] | null | undefined, repo: string): RunPoint[] {
  const t = (h: MbsLogHead) => (h.timestamp ? Date.parse(h.timestamp) : NaN)
  const hs = (heads ?? []).filter((h) => Number.isFinite(t(h))).sort((a, b) => t(a) - t(b))
  const runs = (subs ?? [])
    .filter((s) => s.state === 'accepted' && s.repo.toLowerCase() === repo.toLowerCase() && !s.demo)
    .sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at))
  const seen = new Map<string, number>()
  return runs.map((s, i) => {
    const end = s.finished_at ? Date.parse(s.finished_at) + 5000 : null
    const after = end == null ? undefined : hs.filter((h) => t(h) <= end).pop()
    const base = runLabel(s)
    const nth = (seen.get(base) ?? 0) + 1
    seen.set(base, nth)
    return {
      id: s.id,
      // the same PR again: its next push
      label: i === 0 ? `First run · ${base}` : nth > 1 && s.pr != null ? `${base} again` : base,
      repo: s.repo,
      nodes: s.nodes,
      hits: s.hits,
      frontier: s.frontier,
      t2Ms: s.t2_wall_ms ?? null,
      ledger: after?.size ?? null,
      at: s.created_at,
    }
  })
}

export interface RepoRuns {
  repo: string
  runs: RunPoint[]
}

/** Every repo's accepted runs, the featured repo first, then the others by their first run. */
export function repoRuns(subs: MbsSubmissionSummary[] | null | undefined, heads: MbsLogHead[] | null | undefined, featured: string): RepoRuns[] {
  const repos = new Map<string, number>()
  for (const s of subs ?? []) {
    if (s.state !== 'accepted' || s.demo) continue
    const k = s.repo.toLowerCase()
    const at = Date.parse(s.created_at)
    if (!repos.has(k) || at < repos.get(k)!) repos.set(k, at)
  }
  const f = featured.toLowerCase()
  const order = [...repos.entries()].sort((a, b) => Number(b[0] === f) - Number(a[0] === f) || a[1] - b[1]).map(([k]) => k)
  return order
    .map((k) => {
      const runs = runHistory(subs, heads, k)
      return { repo: runs[0]?.repo ?? k, runs }
    })
    .filter((g) => g.runs.length)
}

// ----------------------------------------------------------------- reuse across repos

export interface CrossReuse {
  /** The run's repo and the repo(s) that had verified its reused boxes. */
  repo: string
  from: string
  nodes: number
  reused: number
  /** Library compiles among the reused boxes, how many libraries they are, and build-script boxes (compile + run). */
  libCompiles: number
  libraries: number
  buildScripts: number
  otherReused: number
  rerun: number
  /** The repo's own crates compiled (the crates it lints). */
  own: number
  /** Lint, format, proofs, guard, plan, tests: checks of the repo's own code. */
  checks: number
  /** Library compiles the ledger had never seen: libraries the other repo doesn't use… */
  libsNew: number
  /** …or builds with other features or settings (the same library also appears among the reused). */
  libsOther: number
  buildRerun: number
  /** One library that was both reused and rebuilt (other features), e.g. chrono. */
  example: string | null
}

const crateOf = (name: string) => (name.split(':')[1] ?? '').replace(/-/g, '_')

/**
 * Why another repo's boxes count for this run: its nodes, split by what was reused (only possible when
 * every reused box came from other repos, as on a repo's first run) and what re-ran. A box's
 * fingerprint is its inputs (source, deps, compiler, settings), so the repo is not in it.
 */
export function crossReuse(nodes: MbsNode[] | null | undefined, w: MbsWork | null | undefined, self: Pick<MbsSubmission, 'id' | 'repo'> | null | undefined): CrossReuse | null {
  if (!nodes?.length || !w?.origins.length || !self) return null
  const others = w.origins.filter((o) => o.submission !== self.id)
  if (!others.length || others.some((o) => !o.repo || o.repo.toLowerCase() === self.repo.toLowerCase())) return null
  const hits = nodes.filter((n) => n.st === 'hit')
  const reusedN = others.reduce((a, o) => a + o.boxes, 0)
  if (reusedN !== hits.length) return null
  const own = new Set(nodes.filter((n) => ['clippy', 'verus', 'fmt'].includes(n.kind)).map((n) => crateOf(n.name)))
  const isScript = (n: MbsNode) => n.kind === 'build-run' || (n.kind === 'rustc' && crateOf(n.name) === 'build_script_build')
  const hitLibs = hits.filter((n) => n.kind === 'rustc' && !isScript(n))
  const hitCrates = new Set(hitLibs.map((n) => crateOf(n.name)))
  const fresh = nodes.filter((n) => n.st !== 'hit')
  const freshLibs = fresh.filter((n) => n.kind === 'rustc' && !own.has(crateOf(n.name)) && !isScript(n))
  const both = [...new Set(freshLibs.map((n) => crateOf(n.name)).filter((c) => hitCrates.has(c)))].sort()
  const libCompiles = hitLibs.length
  const buildScripts = hits.filter(isScript).length
  const ownN = fresh.filter((n) => n.kind === 'rustc' && own.has(crateOf(n.name))).length
  const buildRerun = fresh.filter(isScript).length
  const libsOther = freshLibs.filter((n) => hitCrates.has(crateOf(n.name))).length
  return {
    repo: repoShortName(self.repo),
    from: [...new Set(others.map((o) => repoShortName(o.repo)))].join(', '),
    nodes: nodes.length,
    reused: hits.length,
    libCompiles,
    libraries: hitCrates.size,
    buildScripts,
    otherReused: hits.length - libCompiles - buildScripts,
    rerun: fresh.length,
    own: ownN,
    checks: fresh.filter((n) => n.kind !== 'rustc' && !isScript(n)).length,
    libsNew: freshLibs.length - libsOther,
    libsOther,
    buildRerun,
    example: both.includes('chrono') ? 'chrono' : (both[0] ?? null),
  }
}

// ----------------------------------------------------------------- tests are boxes

export interface TestBoxRun {
  name: string
  /** Tests the verified list says must pass. */
  expected: number
  passed: number
  repeat: number
  /** How cicd knows: re-ran on our machines (`t2`) or the same box was already in the ledger. */
  test: 'ledger' | 't2' | null
  list: 'ledger' | 't2' | null
  /** T2 seconds of the test box, when this run re-ran it. */
  secs: number | null
}

export interface TestBoxes {
  id: string
  repo: string
  pr: number | null
  runs: TestBoxRun[]
  expected: number
  passed: number
  /** Test boxes re-run in T2 / found in the ledger. */
  rerun: number
  ledger: number
  /** Test-list boxes found in the ledger. */
  listsLedger: number
}

/** A submission's test runs (its `tests` block) joined to its test boxes' states and T2 seconds. */
export function testBoxes(v: MbsSubmission | null | undefined, nodes: MbsNode[] | null | undefined): TestBoxes | null {
  const runs = v?.tests?.runs
  if (!v || !runs?.length) return null
  const byKey = new Map((nodes ?? []).map((n) => [n.k, n]))
  const node = (key: string) => byKey.get(key.slice(0, 12))
  const proof = (p: 'ledger' | 't2' | null | undefined, n: MbsNode | undefined): 'ledger' | 't2' | null => p ?? (n ? (n.st === 'hit' ? 'ledger' : 't2') : null)
  const out = runs.map((r) => {
    const tn = node(r.test)
    const test = proof(r.test_proof, tn)
    return {
      name: r.name,
      expected: r.expected,
      passed: r.passed,
      repeat: r.repeat,
      test,
      list: proof(r.testlist_proof, node(r.testlist)),
      secs: test === 't2' ? (tn?.secs ?? null) : null,
    }
  })
  return {
    id: v.id,
    repo: repoShortName(v.repo),
    pr: v.pr ?? null,
    runs: out,
    expected: v.tests?.expected ?? out.reduce((a, r) => a + r.expected, 0),
    passed: v.tests?.passed ?? out.reduce((a, r) => a + r.passed, 0),
    rerun: out.filter((r) => r.test === 't2').length,
    ledger: out.filter((r) => r.test === 'ledger').length,
    listsLedger: out.filter((r) => r.list === 'ledger').length,
  }
}

/** "tests 11/11 re-run", "tests 11/11 (ledger)" or "tests 11/11: 3 re-run, 2 ledger": the mbs/verify wording. */
export function testsLine(t: TestBoxes): string {
  const head = `tests ${count(t.passed)}/${count(t.expected)}`
  if (t.rerun && !t.ledger) return `${head} re-run`
  if (t.ledger && !t.rerun) return `${head} (ledger)`
  return `${head}: ${count(t.rerun)} re-run, ${count(t.ledger)} ledger`
}

export interface OriginView {
  label: string
  repo: string
  boxes: number
  self: boolean
  otherRepo: boolean
}

/** Who verified the boxes a run used: "First run (main)", "PR #61", "this run". Largest first, self last. */
export function originView(w: MbsWork | null | undefined, self: Pick<MbsSubmission, 'id' | 'repo'>): OriginView[] {
  if (!w?.origins.length) return []
  const first = [...w.origins].sort((a, b) => (a.at ?? '').localeCompare(b.at ?? ''))[0]
  const label = (o: MbsWorkOrigin) => {
    if (o.submission === self.id) return 'This run'
    const where = o.pr != null ? `PR #${o.pr}` : (o.ref ?? 'a branch')
    const repo = o.repo && o.repo.toLowerCase() !== self.repo.toLowerCase() ? `${repoShortName(o.repo)} ` : ''
    return o === first && o.boxes > 1 ? `${repo}first run, ${where}` : `${repo}${where}`
  }
  return w.origins
    .map((o) => ({
      label: label(o),
      repo: o.repo,
      boxes: o.boxes,
      self: o.submission === self.id,
      otherRepo: !!o.repo && o.repo.toLowerCase() !== self.repo.toLowerCase(),
    }))
    .sort((a, b) => Number(a.self) - Number(b.self) || b.boxes - a.boxes)
}

// ----------------------------------------------------------------- the three figures

export interface Figure {
  id: 'cold' | 'warm' | 'mbs'
  secs: number
  basis: Basis
  parts: { label: string; secs: number; basis: Basis }[]
  /** The cold cost is a floor when some boxes had no recorded duration. */
  floor?: boolean
}

export interface ThreeFigures {
  cold: Figure | null
  warm: Figure | null
  mbs: Figure | null
}

const r1 = (x: number) => Math.round(x * 10) / 10
const basisOf = (parts: { basis: Basis }[]): Basis => (parts.some((p) => p.basis === 'estimated') ? 'estimated' : 'measured')

/**
 * Machine time for one accepted PR, the work MBS covers (compile, build scripts, lint, proofs) plus the deploy:
 *   cold  = Σ every box's recorded T2 seconds (the release compile is a box too, so the deploy is inside)
 *   warm  = Roadrunner's seconds for the steps MBS replaces on the same code + a median compiling deploy
 *   mbs   = this run's T0/T1 checks + T2 machine time + its deploy (pulled the verified binary)
 * The frontend checks run either way and are left out of both.
 */
export function threeFigures(v: MbsSubmission | null | undefined, s: MbsSavings | null | undefined): ThreeFigures {
  const out: ThreeFigures = { cold: null, warm: null, mbs: null }
  if (!v || !s) return out
  const w = s.work
  if (w && w.secs > 0) out.cold = { id: 'cold', secs: r1(w.secs), basis: 'measured', parts: [{ label: 'Every box once', secs: r1(w.secs), basis: 'measured' }], floor: w.timed < w.boxes }
  const d = s.deploy
  const compile = d.compile ? { label: 'Deploy compiles', secs: d.compile.median_s, basis: 'estimated' as Basis } : null
  const covered = skippedSteps(s)
  if (s.available && s.ci.full && covered.length) {
    const steps = s.ci.full.steps.filter((x) => covered.includes(x.name))
    const ci = r1(steps.reduce((a, x) => a + (x.secs ?? 0), 0))
    const parts = [{ label: `Roadrunner ${covered.filter((n) => steps.find((x) => x.name === n && (x.secs ?? 0) > 0)).join(' + ')}`, secs: ci, basis: 'measured' as Basis }]
    if (compile) parts.push(compile)
    out.warm = { id: 'warm', secs: r1(parts.reduce((a, p) => a + p.secs, 0)), basis: basisOf(parts), parts }
  }
  const t = v.tiers ?? {}
  if (v.state === 'accepted' && t.t2_sum_ms != null) {
    const check = ((t.t0a_ms ?? 0) + (t.t1_ms ?? 0) + (t.t0b_ms ?? 0)) / 1000
    const parts: Figure['parts'] = [
      { label: 'Server checks', secs: r1(check), basis: 'measured' },
      { label: 'Sandbox re‑runs, with setup', secs: r1(t.t2_sum_ms / 1000), basis: 'measured' },
    ]
    if (d.this && d.pulled) parts.push({ label: 'Deploy pulls the binary', secs: d.this.secs, basis: 'measured' })
    else if (d.pull) parts.push({ label: 'Deploy pulls the binary', secs: d.pull.median_s, basis: 'estimated' })
    out.mbs = { id: 'mbs', secs: r1(parts.reduce((a, p) => a + p.secs, 0)), basis: basisOf(parts), parts }
  }
  return out
}

// ----------------------------------------------------------------- the one projection

export interface Weekly {
  /** Seconds of deploy compile avoided per week (ESTIMATED). */
  perWeek: number
  perDeploy: number
  deploys: number
  days: number
  compile: number
  pull: number
  formula: string
}

/** (compile median − pull median) × deploys ÷ days × 7, only when every factor was recorded. */
export function weekly(s: MbsSavings | null | undefined): Weekly | null {
  const d = s?.deploy
  const c = d?.cadence
  if (!s?.available || !d?.compile || !d.pull || !c || c.deploys < 1 || c.days < 1) return null
  const perDeploy = d.compile.median_s - d.pull.median_s
  if (perDeploy <= 0) return null
  const perWeek = (perDeploy * c.deploys * 7) / c.days
  const f = (x: number) => (Number.isInteger(x) ? String(x) : x.toFixed(1))
  return {
    perWeek: Math.round(perWeek),
    perDeploy: r1(perDeploy),
    deploys: c.deploys,
    days: c.days,
    compile: d.compile.median_s,
    pull: d.pull.median_s,
    formula: `(${f(d.compile.median_s)} s − ${f(d.pull.median_s)} s) × ${c.deploys} deploys ÷ ${f(Math.round(c.days * 10) / 10)} days × 7`,
  }
}

// ----------------------------------------------------------------- glossary

export type TermId = 'box' | 'fingerprint' | 'merkle' | 'root' | 'token' | 'ledger' | 'frontier' | 'tiers' | 'sandbox'

export const GLOSSARY: Record<TermId, { term: string; def: string }> = {
  box: { term: 'Box', def: 'One build step (compile a crate, lint it, prove it, run its tests) with its exact inputs and its output.' },
  fingerprint: { term: 'Fingerprint (hash)', def: 'A 64-character code computed from a box’s inputs and command. Same inputs give the same code; change anything and it changes.' },
  merkle: { term: 'Merkle tree', def: 'Hashes paired up, level by level, until one is left. Change one box and only the hashes on its path to the top change.' },
  root: { term: 'Root', def: 'The one hash at the top of the tree. It stands for every box below it.' },
  token: { term: 'Golden token', def: 'The root, with repo and commit, signed with the developer’s SSH key. The signature says who submitted it; the proof is a ledger hit or a re-run.' },
  ledger: { term: 'Ledger', def: 'The server’s append-only list of every box it has verified and its output. Every PR, branch, developer and repo shares it.' },
  frontier: { term: 'Frontier', def: 'The boxes in a run that the ledger has never seen. Only these re-run on our machines.' },
  tiers: { term: 'T0 / T1 / T2', def: 'The server’s checks, cheapest first. T0: who signed it and the tree’s shape. T1: look every box up in the ledger. T2: re-run new boxes, tests too, in a sandbox.' },
  sandbox: { term: 'Sandbox', def: 'A fresh container on our build machines, from the same image as CI, where new boxes re-run before they are trusted.' },
}

// ----------------------------------------------------------------- chapters of the deck

export interface Chapter {
  name: string
  start: number
  count: number
}

/** Consecutive slides with the same `chapter` form one chapter; slides without one form their own. */
export function chaptersOf(slides: { chapter?: string; name: string }[]): Chapter[] {
  const out: Chapter[] = []
  slides.forEach((s, i) => {
    const name = s.chapter ?? s.name
    const last = out[out.length - 1]
    if (last && s.chapter && last.name === name) last.count += 1
    else out.push({ name, start: i, count: 1 })
  })
  return out
}

/** The index of the slide with this id (a `?slide=` link), or 0. */
export function slideIndex(slides: { id: string }[], id: string | null | undefined): number {
  if (!id) return 0
  const i = slides.findIndex((s) => s.id === id)
  return i < 0 ? 0 : i
}
