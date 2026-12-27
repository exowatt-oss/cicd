import { describe, expect, it } from 'vitest'

import type { MbsNode, MbsSavings, MbsSubmission } from '@/api/mbs'

import {
  deckReducer,
  DECK_RUN,
  FEATURED,
  GREEN,
  HEADLINE_RUN,
  SLOW_T2,
  SLOW_T2_NOTE,
  WALK_RUN,
  FORGERIES,
  keyDir,
  kindBoxes,
  nodeParts,
  reRuns,
  savingsView,
  secs,
  skippedSteps,
  swipeDir,
  treeLayout,
  verifySecs,
} from './mbsStory'

// ----------------------------------------------------------------- real data (bingo, 2026-10-26)

/** 84d24bba (PR #64, with Verus), as GET /submissions/{id} returns it. */
const PR64 = {
  id: '84d24bba-d21a-4c9b-b253-baa37fe827e5',
  repo: 'Exowatt-Labs/bingo',
  pr: 64,
  ref: null,
  base_ref: 'main',
  base_commit: '64c57e1',
  head: 'd832d5d95c3a6bf7d8a1dcd95e37239c79da8016',
  tree: '56a0a7db467a26518b3792860c776ecb50264f30',
  signer: 'astherath',
  state: 'accepted',
  nodes: 1184,
  hits: 1168,
  frontier: 16,
  pipeline_root: '7f224cc19880',
  tiers: { t0a_ms: 1730.28, t1_ms: 59.34, t0b_ms: 615.68, upload_ms: 1081.2, t2_wall_ms: 189240, t2_sum_ms: 301300, total_ms: 325226.3 },
  release: { sha256: 'd52f70ad487143be36aacbfe595ff541e281973c0c6e8c76b9fa0247e37c07cb', size: 22867808, path: '$TARGET/release/deps/bingo', deployable: true },
} as unknown as MbsSubmission

const step = (name: string, s: number) => ({ name, secs: s })
const SAV64: MbsSavings = {
  submission: PR64.id,
  repo: 'Exowatt-Labs/bingo',
  available: true,
  since: '2026-10-26T02:23:07Z',
  ci: {
    mbs: { number: 62, event: 'pull_request', secs: 22, steps: [step('clone', 3), step('frontend', 17)] },
    full: { number: 63, event: 'push', secs: 176, steps: [step('clone', 3), step('no-python', 0), step('rust', 162), step('verus', 171), step('frontend', 19)] },
    typical: null,
  },
  deploy: {
    this: { number: 63, event: 'push', secs: 81, steps: [step('clone', 3), step('failsafe-deploy', 76)] },
    pulled: true,
    compile: { n: 6, median_s: 166.5, p90_s: 266, runs: [46, 49, 57, 59, 70, 75] },
    pull: { n: 2, median_s: 75.5, p90_s: null, runs: [51, 63] },
  },
  full_rebuild: { submission: 'eab65f8d-3184-4270-b36f-01b5c12c19b6', nodes: 1183, t2_wall_ms: 732920, t2_sum_ms: 5807000 },
}

const node = (name: string, st: string, secs: number | null = null): MbsNode => ({ key: name, name, kind: name.split(':')[0], st, secs }) as unknown as MbsNode

// ----------------------------------------------------------------- deck

describe('deck navigation', () => {
  const r = deckReducer(7)
  it('steps forward and back, clamped at both ends', () => {
    let s = { index: 0, dir: 0 as const } as ReturnType<typeof r>
    s = r(s, { type: 'prev' })
    expect(s.index).toBe(0)
    s = r(s, { type: 'next' })
    expect(s).toEqual({ index: 1, dir: 1 })
    s = r(s, { type: 'go', index: 6 })
    expect(s).toEqual({ index: 6, dir: 1 })
    const same = r(s, { type: 'next' })
    expect(same).toBe(s)
    expect(r(s, { type: 'prev' })).toEqual({ index: 5, dir: -1 })
    expect(r(s, { type: 'go', index: 99 }).index).toBe(6)
    expect(r(s, { type: 'reset' })).toEqual({ index: 0, dir: 0 })
  })

  it('reads arrow keys but not while typing or with modifiers', () => {
    expect(keyDir({ key: 'ArrowRight' })).toBe(1)
    expect(keyDir({ key: 'ArrowLeft' })).toBe(-1)
    expect(keyDir({ key: 'Enter' })).toBe(0)
    expect(keyDir({ key: 'ArrowRight', metaKey: true })).toBe(0)
    const input = document.createElement('input')
    expect(keyDir({ key: 'ArrowRight', target: input })).toBe(0)
    const sel = document.createElement('select')
    expect(keyDir({ key: 'ArrowLeft', target: sel })).toBe(0)
  })

  it('treats a clear sideways drag as a swipe', () => {
    expect(swipeDir(-80, 5)).toBe(1)
    expect(swipeDir(80, 5)).toBe(-1)
    expect(swipeDir(-30, 0)).toBe(0) // too short
    expect(swipeDir(-80, 70)).toBe(0) // mostly vertical: a scroll
  })
})

// ----------------------------------------------------------------- tree + boxes

describe('the box/tree drawing', () => {
  it('lays out an RFC 6962 tree: n leaves, 2(n-1) edges, the root on top', () => {
    for (const n of [1, 2, 3, 7, 8]) {
      const L = treeLayout(n, 800)
      expect(L.leaves).toHaveLength(n)
      expect(L.edges).toHaveLength(n === 1 ? 1 : 2 * (n - 1))
      expect(L.root.x).toBe(400)
      for (const e of L.edges) expect(e.to.y).toBeLessThan(e.from.y)
      expect(L.leaves.every((p) => p.x >= 0 && p.x + L.box.w <= 800)).toBe(true)
    }
    // 7 leaves: left subtree of 4 (2 joins + its top), right of 3; the overall top is the root token
    expect(treeLayout(7, 800).joins).toHaveLength(5)
  })

  it('shrinks boxes, not text, on a phone', () => {
    const L = treeLayout(7, 340)
    expect(L.box.w).toBeGreaterThanOrEqual(30)
    expect(L.leaves[6].x + L.box.w).toBeLessThanOrEqual(340)
  })

  it('groups nodes into one box per kind with hit/new/mismatch counts', () => {
    const nodes = [node('rustc:bingo:opt-level=3', 'ok', 45.1), node('rustc:serde:opt-level=0', 'hit'), node('verus:bingo-core', 'mismatch', 9.1), node('guard', 'ok', 0.02), node('fmt:bingo-core', 'hit')]
    const b = kindBoxes(nodes)
    expect(b.map((x) => x.kind)).toEqual(['rustc', 'fmt', 'guard', 'verus'])
    expect(b[0]).toMatchObject({ total: 2, hit: 1, fresh: 1, mismatch: 0 })
    expect(b.find((x) => x.kind === 'verus')).toMatchObject({ total: 1, mismatch: 1, fresh: 0 })
    expect(kindBoxes([])).toEqual([])
  })

  it('lists re-run nodes trouble first, then slowest first', () => {
    const r = reRuns([node('a:x', 'ok', 2), node('b:y', 'hit', 99), node('c:z', 'ok', 45), node('verus:bingo-core', 'mismatch', 9)])
    expect(r.map((x) => x.name)).toEqual(['verus:bingo-core', 'c:z', 'a:x'])
    expect(nodeParts('rustc:bingo:opt-level=3')).toEqual({ what: 'rustc', target: 'bingo', detail: 'opt-level=3' })
  })

  it('features hypergoose #69 (day to day first, the walkthrough default), the pilot runs and both recorded forgeries', () => {
    expect(FEATURED.map((f) => f.id.slice(0, 8))).toEqual(['a293bfb1', '1da673a3', '84d24bba', '26b1a47f', '3b068ee9', '9a1da83b'])
    expect(WALK_RUN.slice(0, 8)).toBe('a293bfb1')
    expect(HEADLINE_RUN).toBe(WALK_RUN)
    expect(DECK_RUN.slice(0, 8)).toBe('84d24bba')
    // the admission-bug runs are flagged, never shown as normal
    expect(Object.keys(SLOW_T2).map((id) => id.slice(0, 8)).sort()).toEqual(['1da673a3', '26b1a47f'])
    expect(SLOW_T2_NOTE).toMatch(/ci-dagger v0.10.1/)
    expect(FORGERIES['3b068ee9-8b6e-40bc-abc7-354b9a396a2f']).toMatchObject({ node: 'verus:bingo-core', claimedText: '7151 verified' })
  })
})

// ----------------------------------------------------------------- time saved

describe('time saved', () => {
  it('maps PR #64: gated PR run + MBS vs the same tree with every check; the deploy pulled', () => {
    const v = savingsView(PR64, SAV64, { t2: { attempt: 2 } } as never)
    expect(skippedSteps(SAV64)).toEqual(['no-python', 'rust', 'verus'])
    expect(verifySecs(PR64)).toBeCloseTo(192.7, 1)
    const check = v.rows.find((r) => r.id === 'check')!
    expect(check.without).toMatchObject({ secs: 176, basis: 'measured' })
    expect(check.with!.parts.map((p) => [p.tone, p.secs])).toEqual([
      ['rr', 22],
      ['mbs', 192.7],
    ])
    expect(check.with).toMatchObject({ secs: 214.7, basis: 'measured' })
    const deploy = v.rows.find((r) => r.id === 'deploy')!
    expect(deploy.without).toMatchObject({ secs: 166.5, basis: 'estimated' })
    expect(deploy.with).toMatchObject({ secs: 81, basis: 'measured' })
    expect(v.total).toMatchObject({ without: 342.5, with: 295.7, saved: 46.8, withoutBasis: 'estimated', withBasis: 'measured' })
    expect(v.reuse).toMatchObject({ nodes: 1184, hits: 1168, fresh: 16, t2Ms: 189240, full: { nodes: 1183, ms: 732920 } })
    expect(v.attempts).toBe(2)
    expect(v.notes.some((n) => n.includes('T2 ran 2 times'))).toBe(true)
  })

  it('credits nothing at the PR stage when Roadrunner still ran every check (PR #61)', () => {
    const s: MbsSavings = {
      ...SAV64,
      ci: {
        mbs: { number: 50, secs: 20, steps: [step('clone', 2), step('no-python', 0), step('rust', 2), step('verus', 9), step('frontend', 16)] },
        full: { number: 51, secs: 211, steps: [step('clone', 1), step('no-python', 0), step('rust', 184), step('verus', 207), step('frontend', 31)] },
      },
    }
    const v = savingsView({ ...PR64, pr: 61 } as MbsSubmission, s)
    const check = v.rows.find((r) => r.id === 'check')!
    expect(check.without).toMatchObject({ secs: 20, basis: 'measured' })
    expect(check.with!.secs).toBeGreaterThan(check.without!.secs)
    expect(v.notes[0]).toMatch(/saved nothing at this stage/)
  })

  it('falls back to a labelled median when no push has the same tree', () => {
    const s: MbsSavings = { ...SAV64, ci: { mbs: SAV64.ci.mbs, full: null, typical: { n: 9, median_s: 170, p90_s: 210, runs: [] } } }
    const check = savingsView(PR64, s).rows[0]
    expect(check.without).toMatchObject({ secs: 170, basis: 'estimated' })
    expect(check.without!.source).toMatch(/median of 9 runs/)
  })

  it('omits the PR stage for a base-branch run and estimates an undeployed pull', () => {
    const v = savingsView({ ...PR64, pr: null, ref: 'main' } as MbsSubmission, { ...SAV64, ci: {}, deploy: { ...SAV64.deploy, this: null, pulled: null } })
    expect(v.rows.map((r) => r.id)).toEqual(['deploy'])
    expect(v.rows[0].with).toMatchObject({ secs: 75.5, basis: 'estimated' })
    expect(v.total?.withBasis).toBe('estimated')
  })

  it('shows a deploy that compiled as no saving', () => {
    const v = savingsView(PR64, { ...SAV64, deploy: { ...SAV64.deploy, this: { number: 70, secs: 170, steps: [] }, pulled: false } })
    const d = v.rows.find((r) => r.id === 'deploy')!
    expect(d.without!.secs).toBe(170)
    expect(d.with!.secs).toBe(170)
    expect(v.notes.some((n) => n.includes('still compiled'))).toBe(true)
  })

  it('never invents numbers: rejected runs, missing history and old servers draw no bars', () => {
    expect(savingsView({ ...PR64, state: 'rejected' } as MbsSubmission, SAV64).rows).toEqual([])
    const off = savingsView(PR64, { ...SAV64, available: false, problem: 'No Roadrunner history on this server.' })
    expect(off.rows).toEqual([])
    expect(off.problem).toMatch(/No Roadrunner history/)
    expect(savingsView(PR64, null).problem).toMatch(/does not report/)
  })

  it('formats seconds for the bars', () => {
    expect(secs(2.43)).toBe('2.4 s')
    expect(secs(22)).toBe('22 s')
    expect(secs(176)).toBe('2m 56s')
    expect(secs(120)).toBe('2m')
    expect(secs(null)).toBe('—')
  })
})

describe('push to green (hypergoose PR #69, push 2)', () => {
  it('adds up: record + verify + the rest = 15m 43s, against 21m 36s–24m 57s on GitHub Actions', () => {
    const g = GREEN[WALK_RUN]
    expect(g.with.parts.reduce((a, p) => a + p.secs, 0)).toBe(g.with.secs)
    expect(secs(g.with.secs)).toBe('15m 43s')
    expect(g.with.parts.map((p) => secs(p.secs))).toEqual(['7m 4s', '8m 22s', '17 s'])
    expect([secs(g.without.lo), secs(g.without.hi), secs(g.labelled.secs)]).toEqual(['21m 36s', '24m 57s', '1m 49s'])
    expect(g.without.runs.map((r) => r.secs)).toEqual([g.without.lo, g.without.hi])
    expect(g.left).toMatch(/56m 30s/)
  })
})
