/**
 * "How it works" (MBS, Merkle Build Service): the pure parts behind the slides and the real-run
 * walkthrough — deck navigation, the box/tree layout, the kind boxes of a run, and the time-saved
 * bars. Every number comes from the API (a submission, its nodes, its progress and
 * `/savings`, CONTRACT-CHANGES C9); nothing here models or invents a duration.
 */
import type { MbsNode, MbsProgress, MbsRrRun, MbsSavings, MbsSpread, MbsSubmission } from '@/api/mbs'
import { groupNodes, KIND_ORDER, MEASURED } from '@/lib/mbs'

// ----------------------------------------------------------------- the runs worth walking through

export interface FeaturedRun {
  id: string
  label: string
  note: string
}

/**
 * The real runs worth walking through: hypergoose PR #69 (2026-10-29) with its test boxes, the day-to-day
 * push (the default) and its first push with tests; bingo PR #64 with Verus; hypergoose PR #66's first run
 * (468 of 728 boxes already verified by bingo); and the two recorded forgeries.
 */
export const FEATURED: FeaturedRun[] = [
  { id: 'a293bfb1-3d7e-4195-a01e-fa69099588ff', label: 'hypergoose #69', note: 'Accepted, day to day' },
  { id: '1da673a3-ee11-429b-914c-37fdce69159a', label: 'hypergoose #69', note: 'Accepted, first with tests' },
  { id: '84d24bba-d21a-4c9b-b253-baa37fe827e5', label: 'bingo #64', note: 'Accepted, with Verus' },
  { id: '26b1a47f-f5a3-4725-a9ee-620a26e5d060', label: 'hypergoose #66', note: 'Accepted, first run' },
  { id: '3b068ee9-8b6e-40bc-abc7-354b9a396a2f', label: 'bingo #64, forged', note: 'Rejected' },
  { id: '9a1da83b-6d45-49e7-bf4f-aca178a038d1', label: 'bingo #61, forged', note: 'Rejected' },
]
/** The walkthrough opens on the day-to-day push; the slides tell the story with bingo PR #64. */
export const WALK_RUN = FEATURED[0].id
export const DECK_RUN = FEATURED[2].id
/** The "faster over time" headline: hypergoose PR #69's day-to-day push. */
export const HEADLINE_RUN = WALK_RUN

/**
 * Runs whose T2 wall time is not normal: an admission bug made every heavy box wait out the
 * 5-minute starve (fixed in ci-dagger v0.10.1, cicd #62). Charts flag them and never call them typical.
 */
export const SLOW_T2: Record<string, string> = {
  '1da673a3-ee11-429b-914c-37fdce69159a': 'T2 hit a scheduling bug: each heavy box waited 5 min first. Fixed in ci-dagger v0.10.1.',
  '26b1a47f-f5a3-4725-a9ee-620a26e5d060': 'T2 hit a scheduling bug: heavy boxes waited instead of running side by side. Fixed in ci-dagger v0.10.1.',
}
export const SLOW_T2_NOTE = 'Slowed by a T2 scheduling bug (heavy boxes waited 5 min each), fixed in ci-dagger v0.10.1. Not normal.'

export interface GreenPart {
  label: string
  secs: number
  tone: 'local' | 'mbs' | 'gap'
  note?: string
}

/** Push to a green PR, clock time (MEASURED): with MBS vs the GitHub Actions Rust job that ran the e2e journeys. */
export interface PushToGreen {
  run: string
  repo: string
  pr: number
  with: { secs: number; parts: GreenPart[] }
  /** GitHub Actions Rust job with E2E on this repo's PRs: fastest and slowest recorded run. */
  without: { lo: number; hi: number; runs: { secs: number; url: string }[] }
  /** The same job on this PR with the `mbs` label (E2E skipped); it runs alongside, not in the way. */
  labelled: { secs: number; url: string }
  /** The other push of the PR, left out of the comparison, and why. */
  left: string
}

/**
 * hypergoose PR #69, push 2 (735ca29, the day-to-day case), from the measured end-to-end PR (Feads exowatt-cgc):
 * record 7m04s (6.4 min of it the e2e journeys) + MBS verify 8m22s = green 15m43s after the push. The
 * GitHub Actions Rust job with E2E took 21m36s (hypergoose #69 push 1) to 24m57s (hypergoose #68).
 */
export const GREEN: Record<string, PushToGreen> = {
  'a293bfb1-3d7e-4195-a01e-fa69099588ff': {
    run: 'a293bfb1-3d7e-4195-a01e-fa69099588ff',
    repo: 'hypergoose',
    pr: 69,
    with: {
      secs: 943,
      parts: [
        { label: 'Record on your machine', secs: 424, tone: 'local', note: '6.4 min of it: the e2e journeys' },
        { label: 'MBS verify', secs: 502, tone: 'mbs', note: 'T2 re‑ran 19 boxes in 8m 3s' },
        { label: 'Submit and status', secs: 17, tone: 'gap' },
      ],
    },
    without: {
      lo: 1296,
      hi: 1497,
      runs: [
        { secs: 1296, url: 'https://github.com/Exowatt-Labs/hypergoose/actions/runs/40774123365/job/123118798414' },
        { secs: 1497, url: 'https://github.com/Exowatt-Labs/hypergoose/actions/runs/40770522451/job/123106146104' },
      ],
    },
    labelled: { secs: 109, url: 'https://github.com/Exowatt-Labs/hypergoose/actions/runs/40791462010/job/123177438647' },
    left: 'Push 1 (the first with tests) is left out: its T2 hit a scheduling bug (56m 30s), fixed in ci-dagger v0.10.1.',
  },
}

export interface Forgery {
  node: string
  /** The node's key: the fingerprint of its inputs. */
  key: string
  claimed: string
  rebuilt: string
  /** What the forged record said vs what the rebuild printed (Verus only). */
  claimedText?: string
  rebuiltText?: string
}

/**
 * The two recorded negative tests (out/verus.md, out/t2fix.md): a correctly signed run whose one
 * output was rewritten. The server keeps only the honest output, so the forged hash is recorded here.
 */
export const FORGERIES: Record<string, Forgery> = {
  '3b068ee9-8b6e-40bc-abc7-354b9a396a2f': {
    node: 'verus:bingo-core',
    key: 'dad136790ef2',
    claimed: 'f6f9f320bf3e',
    rebuilt: '641d5189968b',
    claimedText: '7151 verified',
    rebuiltText: '715 verified, 0 errors',
  },
  '9a1da83b-6d45-49e7-bf4f-aca178a038d1': { node: 'rustc:bingo:opt-level=3', key: '2c24c4343bad', claimed: '9ad82ac59111', rebuilt: '9e54cdd7c257' },
}

/** The forgery the slides show when the API is unreachable: PR #64's Verus node. */
export const TAMPER_SLIDE = FORGERIES['3b068ee9-8b6e-40bc-abc7-354b9a396a2f']

/** What a repo's test boxes depend on, in one line (hypergoose: the backend tree and the test exe). */
export const TEST_INPUTS: Record<string, string> = {
  hypergoose: 'Their inputs are backend/ and the test exe: change backend/ and the journeys re‑run; leave it alone and none do.',
}

// ----------------------------------------------------------------- deck navigation

export interface DeckState {
  index: number
  /** +1 forward, -1 back, 0 first paint: picks the transition direction. */
  dir: -1 | 0 | 1
}

export type DeckAction = { type: 'next' } | { type: 'prev' } | { type: 'go'; index: number } | { type: 'reset' }

/** Clamped (no wrap-around): the last slide stays the last one. */
export function deckReducer(count: number) {
  return (s: DeckState, a: DeckAction): DeckState => {
    const last = Math.max(0, count - 1)
    const to = (i: number): DeckState => {
      const index = Math.min(last, Math.max(0, i))
      return index === s.index ? s : { index, dir: index > s.index ? 1 : -1 }
    }
    switch (a.type) {
      case 'next':
        return to(s.index + 1)
      case 'prev':
        return to(s.index - 1)
      case 'go':
        return to(a.index)
      case 'reset':
        return { index: 0, dir: 0 }
    }
  }
}

/** A horizontal swipe: far enough and clearly more sideways than vertical. */
export function swipeDir(dx: number, dy: number, min = 48): -1 | 0 | 1 {
  if (Math.abs(dx) < min || Math.abs(dx) < Math.abs(dy) * 1.5) return 0
  return dx < 0 ? 1 : -1
}

/** Arrow keys move the deck unless the user is typing or a modifier is held. */
export function keyDir(e: { key: string; altKey?: boolean; ctrlKey?: boolean; metaKey?: boolean; shiftKey?: boolean; target?: EventTarget | null }): -1 | 0 | 1 {
  if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return 0
  const t = e.target as HTMLElement | null
  const tag = t?.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || t?.isContentEditable) return 0
  if (e.key === 'ArrowRight' || e.key === 'PageDown') return 1
  if (e.key === 'ArrowLeft' || e.key === 'PageUp') return -1
  return 0
}

// ----------------------------------------------------------------- the boxes of a run

export interface KindBox {
  kind: string
  label: string
  total: number
  hit: number
  fresh: number
  mismatch: number
  error: number
}

const SHORT: Record<string, string> = { 'build-run': 'build', rustc: 'rustc', clippy: 'clippy' }
export const kindLabel = (k: string) => SHORT[k] ?? k

/** One box per node kind, in the ledger's kind order, with how many of its nodes were known. */
export function kindBoxes(nodes: MbsNode[] | null | undefined, kinds?: string[]): KindBox[] {
  if (!nodes?.length) return []
  return groupNodes(nodes, kinds).map((g) => ({
    kind: g.kind,
    label: kindLabel(g.kind),
    total: g.nodes.length,
    hit: g.counts.hit,
    fresh: g.counts.new,
    mismatch: g.counts.mismatch,
    error: g.counts.error,
  }))
}

/** The slides' boxes before any run has loaded: the measured bingo node mix (MEASURED.byKind). */
export function measuredBoxes(): KindBox[] {
  const by = MEASURED.byKind as Record<string, number>
  return KIND_ORDER.filter((k) => by[k]).map((k) => ({ kind: k, label: kindLabel(k), total: by[k], hit: by[k], fresh: 0, mismatch: 0, error: 0 }))
}

export interface ReRun {
  name: string
  kind: string
  st: string
  secs: number | null
}

/** The nodes T2 re-ran: trouble first, then slowest first. */
export function reRuns(nodes: MbsNode[] | null | undefined): ReRun[] {
  const order: Record<string, number> = { mismatch: 0, error: 1, ok: 2, frontier: 2 }
  return (nodes ?? [])
    .filter((n) => n.st !== 'hit')
    .map((n) => ({ name: n.name, kind: n.kind, st: n.st, secs: n.secs ?? null }))
    .sort((a, b) => (order[a.st] ?? 3) - (order[b.st] ?? 3) || (b.secs ?? 0) - (a.secs ?? 0) || a.name.localeCompare(b.name))
}

/** "rustc:bingo:opt-level=3" → { what: "rustc", target: "bingo", detail: "opt-level=3" } */
export function nodeParts(name: string): { what: string; target: string; detail: string } {
  const [what, target = '', ...rest] = name.split(':')
  return { what, target, detail: rest.join(':') }
}

// ----------------------------------------------------------------- Merkle tree layout

export interface TreePoint {
  x: number
  y: number
}

export interface TreeLayout {
  width: number
  height: number
  box: { w: number; h: number }
  leaves: TreePoint[] // top-left corner of each box
  joins: TreePoint[] // internal hash nodes (not the root)
  root: TreePoint // centre of the root token
  edges: { from: TreePoint; to: TreePoint; level: number }[]
}

interface Sub {
  x: number
  y: number
  height: number
}

/**
 * RFC 6962 shape: the left subtree takes the largest power of two below n, so the drawing is
 * the same tree the ledger hashes. Pixel units, so labels keep their size on a phone.
 */
export function treeLayout(n: number, width: number, opts: { gap?: number; boxH?: number; level?: number; tokenH?: number } = {}): TreeLayout {
  const count = Math.max(1, n)
  const narrow = width < 480
  const gap = opts.gap ?? (narrow ? 6 : 14)
  const boxW = Math.max(30, Math.min(104, (width - 4 - gap * (count - 1)) / count))
  const boxH = opts.boxH ?? (narrow ? 50 : 64)
  const rowW = boxW * count + gap * (count - 1)
  const x0 = (width - rowW) / 2
  const depth = count > 1 ? Math.ceil(Math.log2(count)) : 1
  const level = opts.level ?? (narrow ? 30 : 40)
  const tokenH = opts.tokenH ?? 40
  const root = { x: width / 2, y: 2 + tokenH / 2 }
  const leafY = root.y + tokenH / 2 + 14 + depth * level
  const leaves = Array.from({ length: count }, (_, i) => ({ x: x0 + i * (boxW + gap), y: leafY }))
  const edges: TreeLayout['edges'] = []
  const joins: TreePoint[] = []
  const yOf = (h: number) => leafY - 14 - (h - 1) * level

  const build = (lo: number, hi: number): Sub => {
    if (hi - lo === 1) return { x: leaves[lo].x + boxW / 2, y: leafY, height: 0 }
    let k = 1
    while (k * 2 < hi - lo) k *= 2
    const l = build(lo, lo + k)
    const r = build(lo + k, hi)
    const me: Sub = { x: (l.x + r.x) / 2, y: 0, height: Math.max(l.height, r.height) + 1 }
    me.y = yOf(me.height)
    edges.push({ from: l, to: me, level: me.height }, { from: r, to: me, level: me.height })
    if (lo !== 0 || hi !== count) joins.push(me)
    return me
  }

  const top = build(0, count)
  if (count === 1) edges.push({ from: top, to: root, level: 1 })
  else {
    // the topmost join is the token itself
    top.x = root.x
    top.y = root.y
  }
  const pt = (p: TreePoint): TreePoint => ({ x: p.x, y: p.y })
  return {
    width,
    height: leafY + boxH + 2,
    box: { w: boxW, h: boxH },
    leaves,
    joins: joins.map(pt),
    root,
    edges: edges.map((e) => ({ from: pt(e.from), to: pt(e.to), level: e.level })),
  }
}

// ----------------------------------------------------------------- time saved

export type Basis = 'measured' | 'estimated'
export type PartTone = 'rr' | 'mbs' | 'compile' | 'pull'

export interface BarPart {
  label: string
  secs: number
  tone: PartTone
}

export interface Bar {
  secs: number
  basis: Basis
  parts: BarPart[]
  /** Where the number comes from, in a few words. */
  source: string
  href?: string | null
}

export interface SavingsRow {
  id: 'check' | 'deploy'
  label: string
  without: Bar | null
  with: Bar | null
}

export interface SavingsView {
  rows: SavingsRow[]
  total: { without: number; with: number; saved: number; pct: number; withoutBasis: Basis; withBasis: Basis } | null
  reuse: { nodes: number; hits: number; fresh: number; pct: number; t2Ms: number | null; full: { nodes: number; ms: number } | null } | null
  /** T2 ran more than once (a retried job): the bar shows the recorded attempt only. */
  attempts: number | null
  verdict: 'accepted' | 'rejected' | 'pending'
  notes: string[]
  problem: string | null
}

const sum = (xs: number[]) => xs.reduce((a, b) => a + b, 0)
const pos = (v: number | null | undefined) => (v != null && Number.isFinite(v) && v > 0 ? v : 0)
const r1 = (v: number) => Math.round(v * 10) / 10

/** Seconds MBS itself spent: T0a + T1 + T0b + upload + T2 (wall), as recorded on the submission. */
export function verifySecs(v: Pick<MbsSubmission, 'tiers'>): number {
  const t = v.tiers ?? {}
  return r1((pos(t.t0a_ms) + pos(t.t1_ms) + pos(t.t0b_ms) + pos(t.upload_ms) + pos(t.t2_wall_ms)) / 1000)
}

/** Server checks before any re-run: T0a + T1 + T0b. */
export function checkSecs(v: Pick<MbsSubmission, 'tiers'>): number {
  const t = v.tiers ?? {}
  return (pos(t.t0a_ms) + pos(t.t1_ms) + pos(t.t0b_ms)) / 1000
}

const stepSet = (r: MbsRrRun | null | undefined) => new Set((r?.steps ?? []).map((s) => s.name).filter((n) => n !== 'clone'))
const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`
const medianOf = (s: MbsSpread, what: string) => `median of ${plural(s.n, what)}`

/** Steps the PR's Roadrunner run skipped because MBS covers them ([] = it ran everything). */
export function skippedSteps(s: MbsSavings | null | undefined): string[] {
  const mine = s?.ci.mbs
  const full = s?.ci.full
  if (!mine || !full) return []
  const ran = stepSet(mine)
  return [...stepSet(full)].filter((n) => !ran.has(n))
}

/**
 * Clock time per change, stage by stage (each stage's recorded duration): without MBS (Roadrunner runs every check, the deploy
 * compiles) vs with MBS (Roadrunner skips what MBS covers, MBS verifies, the deploy pulls).
 * MEASURED = this run's own recorded seconds; ESTIMATED = a median of other recorded runs.
 */
export function savingsView(v: MbsSubmission, s: MbsSavings | null | undefined, p?: MbsProgress | null): SavingsView {
  const verdict = v.state === 'accepted' ? 'accepted' : v.state === 'rejected' || v.state === 'error' ? 'rejected' : 'pending'
  const nodes = v.nodes ?? 0
  const full = s?.full_rebuild && s.full_rebuild.submission !== v.id && s.full_rebuild.t2_wall_ms ? { nodes: s.full_rebuild.nodes, ms: s.full_rebuild.t2_wall_ms } : null
  const reuse = nodes ? { nodes, hits: v.hits ?? 0, fresh: v.frontier ?? 0, pct: (v.hits ?? 0) / nodes, t2Ms: v.tiers?.t2_wall_ms ?? null, full } : null
  const attempts = p?.t2?.attempt && p.t2.attempt > 1 ? p.t2.attempt : null
  const out: SavingsView = { rows: [], total: null, reuse, attempts, verdict, notes: [], problem: null }
  if (!s) {
    out.problem = 'This server does not report Roadrunner timings yet.'
    return out
  }
  if (!s.available) {
    out.problem = s.problem ?? 'No Roadrunner history on this server.'
    return out
  }
  if (verdict !== 'accepted') return out

  // ---- check the PR
  const mine = s.ci.mbs ?? null
  const mbs = verifySecs(v)
  if (v.pr != null) {
    const skipped = skippedSteps(s)
    const gated = skipped.length > 0 || (!s.ci.full && !!s.ci.typical)
    let without: Bar | null = null
    if (mine && !gated) {
      without = { secs: mine.secs, basis: 'measured', parts: [{ label: 'Roadrunner, every check', secs: mine.secs, tone: 'rr' }], source: `Roadrunner #${mine.number} on this PR ran every check`, href: mine.url }
      out.notes.push('Roadrunner still ran every check on this PR, so MBS saved nothing at this stage.')
    } else if (s.ci.full) {
      const f = s.ci.full
      without = { secs: f.secs, basis: 'measured', parts: [{ label: 'Roadrunner, every check', secs: f.secs, tone: 'rr' }], source: `Roadrunner #${f.number}: the same code on ${v.base_ref || 'main'}, every check`, href: f.url }
    } else if (s.ci.typical) {
      const t = s.ci.typical
      without = { secs: t.median_s, basis: 'estimated', parts: [{ label: 'Roadrunner, every check', secs: t.median_s, tone: 'rr' }], source: `Roadrunner, ${medianOf(t, 'run')} with every check` }
    }
    const parts: BarPart[] = []
    if (mine) parts.push({ label: gated ? 'Roadrunner, the rest' : 'Roadrunner, every check', secs: mine.secs, tone: 'rr' })
    parts.push({ label: 'MBS verify', secs: mbs, tone: 'mbs' })
    const withBar: Bar = { secs: r1(sum(parts.map((x) => x.secs))), basis: 'measured', parts, source: mine ? `Roadrunner #${mine.number} on this PR + this run's MBS tiers` : "This run's MBS tiers", href: mine?.url }
    out.rows.push({ id: 'check', label: 'Check the PR', without, with: withBar })
  }

  // ---- deploy
  const d = s.deploy
  let dWithout: Bar | null = null
  let dWith: Bar | null = null
  if (d.this && d.pulled === false) {
    const b: Bar = { secs: d.this.secs, basis: 'measured', parts: [{ label: 'Compile', secs: d.this.secs, tone: 'compile' }], source: `Roadrunner #${d.this.number} compiled: it ran before the verified binary existed`, href: d.this.url }
    dWithout = b
    dWith = b
    out.notes.push('This deploy still compiled: it started before the verified binary existed.')
  } else {
    if (d.compile) dWithout = { secs: d.compile.median_s, basis: 'estimated', parts: [{ label: 'Compile', secs: d.compile.median_s, tone: 'compile' }], source: `${medianOf(d.compile, 'deploy')} that compiled` }
    if (d.this) dWith = { secs: d.this.secs, basis: 'measured', parts: [{ label: 'Pull the verified binary', secs: d.this.secs, tone: 'pull' }], source: `Roadrunner #${d.this.number} installed this run's binary`, href: d.this.url }
    else if (d.pull) dWith = { secs: d.pull.median_s, basis: 'estimated', parts: [{ label: 'Pull the verified binary', secs: d.pull.median_s, tone: 'pull' }], source: `Not deployed yet: ${medianOf(d.pull, 'deploy')} that pulled` }
  }
  if (dWithout || dWith) out.rows.push({ id: 'deploy', label: 'Deploy', without: dWithout, with: dWith })

  if (out.rows.length && out.rows.every((r) => r.without && r.with)) {
    const w = r1(sum(out.rows.map((r) => r.without!.secs)))
    const m = r1(sum(out.rows.map((r) => r.with!.secs)))
    const basisOf = (bars: Bar[]): Basis => (bars.some((b) => b.basis === 'estimated') ? 'estimated' : 'measured')
    out.total = {
      without: w,
      with: m,
      saved: r1(w - m),
      pct: w ? (w - m) / w : 0,
      withoutBasis: basisOf(out.rows.map((r) => r.without!)),
      withBasis: basisOf(out.rows.map((r) => r.with!)),
    }
  }
  if (attempts) out.notes.push(`T2 ran ${attempts} times on this run (a retried job); the bar shows the recorded attempt.`)
  if (out.rows.length) out.notes.push('Not counted: recording the run on the developer’s own machine.')
  return out
}

/** "3m 9s" / "22 s" / "2.4 s" for the bars and captions. */
export function secs(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—'
  if (v < 10) return `${(Math.round(v * 10) / 10).toString()} s`
  const t = Math.round(v)
  if (t < 60) return `${t} s`
  const m = Math.floor(t / 60)
  const r = t % 60
  return r ? `${m}m ${r}s` : `${m}m`
}
