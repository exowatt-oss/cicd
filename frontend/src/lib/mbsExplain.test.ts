import { describe, expect, it } from 'vitest'

import type { MbsNode, MbsSavings, MbsSubmission, MbsSubmissionSummary, MbsWork } from '@/api/mbs'

import { FIXTURE_BOX } from './mbsFixtureBox'
import { FIXTURE } from './mbsFixtures'
import { boxParts, chaptersOf, crossReuse, GLOSSARY, kindInfo, merkleLevels, originView, repoRuns, runHistory, shortCommand, slideIndex, stageWork, STAGES, testBoxes, testsLine, threeFigures, treeDepth, weekly } from './mbsExplain'

// PR #64 on prod (2026-10-28): the DAG priced from scratch at each box's recorded T2 seconds
const WORK: MbsWork = {
  boxes: 1184,
  timed: 1184,
  secs: 2648.4,
  rerun: 16,
  rerun_secs: 292.2,
  local_secs: 18330,
  kinds: [
    { kind: 'rustc', boxes: 1093, timed: 1093, secs: 2396.6, rerun: 6, rerun_secs: 155.0 },
    { kind: 'clippy', boxes: 7, timed: 7, secs: 126.7, rerun: 7, rerun_secs: 126.7 },
    { kind: 'build-run', boxes: 79, timed: 79, secs: 73.9, rerun: 0, rerun_secs: 0 },
    { kind: 'plan', boxes: 1, timed: 1, secs: 40.1, rerun: 0, rerun_secs: 0 },
    { kind: 'verus', boxes: 1, timed: 1, secs: 9.1, rerun: 1, rerun_secs: 9.1 },
    { kind: 'fmt', boxes: 2, timed: 2, secs: 1.6, rerun: 1, rerun_secs: 0.9 },
    { kind: 'guard', boxes: 1, timed: 1, secs: 0.4, rerun: 1, rerun_secs: 0.4 },
  ],
  origins: [
    { submission: 'seed', repo: 'Exowatt-Labs/bingo', ref: 'main', at: '2026-10-26T02:30:00Z', boxes: 1166 },
    { submission: 'pr61', repo: 'Exowatt-Labs/bingo', pr: 61, at: '2026-10-26T06:40:00Z', boxes: 1 },
    { submission: 'main2', repo: 'Exowatt-Labs/bingo', ref: 'main', at: '2026-10-26T15:00:00Z', boxes: 1 },
    { submission: 'pr64', repo: 'Exowatt-Labs/bingo', pr: 64, at: '2026-10-26T15:50:00Z', boxes: 16 },
  ],
}

const SAV: MbsSavings = {
  submission: 'pr64',
  repo: 'Exowatt-Labs/bingo',
  available: true,
  ci: {
    mbs: { number: 62, secs: 22, steps: [{ name: 'clone', secs: 3 }, { name: 'frontend', secs: 17 }] },
    full: {
      number: 63,
      secs: 176,
      steps: [
        { name: 'clone', secs: 3 },
        { name: 'no-python', secs: 0 },
        { name: 'rust', secs: 162 },
        { name: 'verus', secs: 171 },
        { name: 'frontend', secs: 19 },
      ],
    },
  },
  deploy: {
    this: { number: 63, secs: 81, steps: [] },
    pulled: true,
    compile: { n: 6, median_s: 166.5, p90_s: 266, runs: [46, 49, 57, 59, 70, 75] },
    pull: { n: 2, median_s: 75.5, runs: [51, 63] },
    cadence: { deploys: 9, days: 3.6 },
  },
  work: WORK,
}

const SUB = {
  id: 'pr64',
  repo: 'Exowatt-Labs/bingo',
  pr: 64,
  state: 'accepted',
  nodes: 1184,
  hits: 1168,
  frontier: 16,
  tiers: { t0a_ms: 1.6, t1_ms: 12, t0b_ms: 2400, t2_wall_ms: 189_000, t2_sum_ms: 301_000 },
} as unknown as MbsSubmission

describe('stages of a run', () => {
  it('groups the kinds into the stages people know, in a fixed order', () => {
    const v = stageWork(WORK)!
    expect(v.stages.map((s) => s.id)).toEqual(['compile', 'build', 'lint', 'proofs', 'plan'])
    const lint = v.stages.find((s) => s.id === 'lint')!
    expect(lint.boxes).toBe(10)
    expect(lint.secs).toBeCloseTo(128.7)
    expect(lint.rerunSecs).toBeCloseTo(128)
    expect(v.total.secs).toBe(2648.4)
    expect(v.reused).toBeCloseTo((2648.4 - 292.2) / 2648.4)
    expect(v.partial).toBe(false)
    // every known kind lands in a stage, and build-run is the build script, not linking
    for (const s of STAGES) for (const k of s.kinds) expect(kindInfo(k).stage).toBe(s.id)
    expect(kindInfo('build-run').does).toMatch(/build script/)
  })

  it('keeps unknown kinds as "Other" and flags a partial total', () => {
    const v = stageWork({ ...WORK, timed: 1000, kinds: [...WORK.kinds, { kind: 'wasm', boxes: 3, timed: 0, secs: 0, rerun: 0, rerun_secs: 0 }] })!
    expect(v.stages.at(-1)).toMatchObject({ id: 'other', boxes: 3 })
    expect(v.partial).toBe(true)
    expect(stageWork(null)).toBeNull()
    expect(stageWork({ ...WORK, boxes: 0 })).toBeNull()
  })
})

describe('one box up close', () => {
  it('reads a real ledger body as inputs, command and outputs', () => {
    const p = boxParts(FIXTURE_BOX)!
    expect(p.sources).toHaveLength(7)
    expect(p.sources[0].path).toBe('backend/crates/bingo-core')
    expect(p.layout).toBe(true)
    // .rlib and .rmeta of one crate are one upstream output
    expect(p.deps.length).toBeGreaterThan(10)
    expect(p.deps.map((d) => d.crate)).toContain('convert_case')
    expect(p.deps.find((d) => d.crate === 'convert_case')!.files).toBe(2)
    expect(p.toolchain).toMatch(/^5ac734fb/)
    expect(p.env).toBe(23)
    expect(p.outputs.map((o) => o.path)).toEqual(['libbingo_core-ec1bc6b9ed1f67d0.rlib', 'libbingo_core-ec1bc6b9ed1f67d0.rmeta'])
    expect(shortCommand(p, 2)).toBe('rustc --crate-name bingo_core')
    expect(boxParts(null)).toBeNull()
    expect(boxParts({ ...FIXTURE_BOX, body: null })).toBeNull()
  })
})

describe('the Merkle drawing', () => {
  it('pairs leaves up to one root and lights only the changed path', () => {
    const lv = merkleLevels(8, [2])
    expect(lv.map((l) => l.length)).toEqual([8, 4, 2, 1])
    expect(lv.map((l) => l.filter((n) => n.changed).map((n) => n.i))).toEqual([[2], [1], [0], [0]])
    // an odd node is carried up
    expect(merkleLevels(5).map((l) => l.length)).toEqual([5, 3, 2, 1])
    expect(treeDepth(1184)).toBe(11)
    expect(treeDepth(1)).toBe(0)
  })
})

describe('runs over time', () => {
  const sum = (id: string, at: string, fin: string, frontier: number, extra: Partial<MbsSubmissionSummary> = {}): MbsSubmissionSummary => ({
    id,
    repo: 'Exowatt-Labs/bingo',
    head: 'h',
    signer: 'astherath',
    state: 'accepted',
    nodes: 1184,
    hits: 1184 - frontier,
    frontier,
    created_at: at,
    finished_at: fin,
    ...extra,
  })
  it('orders accepted runs of the repo and reads the ledger size after each', () => {
    const subs = [
      sum('c', '2026-10-26T15:20:00Z', '2026-10-26T16:02:10Z', 16, { pr: 64, t2_wall_ms: 189_000 }),
      sum('a', '2026-10-26T02:30:00Z', '2026-10-26T06:35:20Z', 1183, { ref: 'main', t2_wall_ms: 732_920 }),
      sum('x', '2026-10-26T03:00:00Z', '2026-10-26T03:10:00Z', 5, { state: 'rejected' }),
      sum('h', '2026-10-28T10:00:00Z', '2026-10-28T16:24:30Z', 260, { repo: 'Exowatt-Labs/hypergoose' }),
      sum('b', '2026-10-26T06:48:32Z', '2026-10-26T06:49:36.539Z', 11, { pr: 61, t2_wall_ms: 53_900 }),
    ]
    const heads = [
      { size: 1226, root: 'r4', timestamp: '2026-10-26T16:02:12Z' },
      { size: 0, root: 'r0', timestamp: '2026-10-26T02:23:07Z' },
      { size: 1183, root: 'r1', timestamp: '2026-10-26T06:35:21Z' },
      { size: 1194, root: 'r2', timestamp: '2026-10-26T06:49:36.512Z' },
      { size: 1486, root: 'r5', timestamp: '2026-10-28T16:24:36Z' },
    ]
    const h = runHistory(subs, heads, 'exowatt-labs/bingo')
    expect(h.map((p) => [p.label, p.frontier, p.ledger])).toEqual([
      ['First run · main', 1183, 1183],
      ['PR #61', 11, 1194],
      ['PR #64', 16, 1226],
    ])
    expect(h[0].t2Ms).toBe(732_920)
    expect(runHistory(null, null, 'x')).toEqual([])
  })

  it('names where reused boxes came from: largest first, this run last, other repos marked', () => {
    const o = originView(WORK, { id: 'pr64', repo: 'Exowatt-Labs/bingo' })
    expect(o.map((x) => [x.label, x.boxes, x.self])).toEqual([
      ['first run, main', 1166, false],
      ['PR #61', 1, false],
      ['main', 1, false],
      ['This run', 16, true],
    ])
    const hg = originView(
      { ...WORK, origins: [{ submission: 'seed', repo: 'Exowatt-Labs/bingo', ref: 'main', at: '2026-10-26T02:30:00Z', boxes: 468 }, { submission: 'hg', repo: 'Exowatt-Labs/hypergoose', pr: 66, at: '2026-10-28T10:00:00Z', boxes: 260 }] },
      { id: 'hg', repo: 'Exowatt-Labs/hypergoose' },
    )
    expect(hg[0]).toMatchObject({ label: 'bingo first run, main', otherRepo: true })
    expect(originView(null, { id: 'x', repo: 'r' })).toEqual([])
  })
})

describe('the three figures', () => {
  it('cold = Σ box seconds, warm = the replaced Roadrunner steps + a compiling deploy, MBS = checks + T2 + pull', () => {
    const f = threeFigures(SUB, SAV)
    expect(f.cold).toMatchObject({ secs: 2648.4, basis: 'measured', floor: false })
    // rust 162 + verus 171 (no-python ran 0 s) + the median compiling deploy 166.5
    expect(f.warm!.secs).toBe(499.5)
    expect(f.warm!.basis).toBe('estimated')
    expect(f.warm!.parts.map((p) => p.label)).toEqual(['Roadrunner rust + verus', 'Deploy compiles'])
    // 2.4 s of checks + 301 s of T2 + this run's own 81 s deploy that pulled
    expect(f.mbs!.secs).toBe(384.4)
    expect(f.mbs!.basis).toBe('measured')
  })

  it('leaves out a figure it cannot back with a recording', () => {
    expect(threeFigures(SUB, { ...SAV, work: null }).cold).toBeNull()
    expect(threeFigures(SUB, { ...SAV, ci: {} }).warm).toBeNull()
    expect(threeFigures({ ...SUB, state: 'rejected' } as MbsSubmission, SAV).mbs).toBeNull()
    const unmerged = threeFigures(SUB, { ...SAV, deploy: { ...SAV.deploy, this: null, pulled: null } })
    expect(unmerged.mbs!.basis).toBe('estimated')
    expect(threeFigures(null, SAV)).toEqual({ cold: null, warm: null, mbs: null })
  })
})

describe('the weekly estimate', () => {
  it('shows its formula and needs every factor', () => {
    const w = weekly(SAV)!
    expect(w.perDeploy).toBe(91)
    expect(w.perWeek).toBe(Math.round((91 * 9 * 7) / 3.6))
    expect(w.formula).toBe('(166.5 s − 75.5 s) × 9 deploys ÷ 3.6 days × 7')
    expect(weekly({ ...SAV, deploy: { ...SAV.deploy, cadence: null } })).toBeNull()
    expect(weekly({ ...SAV, deploy: { ...SAV.deploy, cadence: { deploys: 0, days: 3 } } })).toBeNull()
    expect(weekly({ ...SAV, deploy: { ...SAV.deploy, pull: { n: 1, median_s: 200, runs: [200] } } })).toBeNull()
    expect(weekly({ ...SAV, available: false })).toBeNull()
  })
})

describe('chapters and glossary', () => {
  it('groups consecutive slides by chapter and finds a linked slide', () => {
    const slides = [
      { id: 'a', name: 'A', chapter: 'Why' },
      { id: 'b', name: 'B', chapter: 'Why' },
      { id: 'c', name: 'C', chapter: 'Box' },
      { id: 'd', name: 'Lone' },
    ]
    expect(chaptersOf(slides)).toEqual([
      { name: 'Why', start: 0, count: 2 },
      { name: 'Box', start: 2, count: 1 },
      { name: 'Lone', start: 3, count: 1 },
    ])
    expect(slideIndex(slides, 'c')).toBe(2)
    expect(slideIndex(slides, 'nope')).toBe(0)
    expect(slideIndex(slides, null)).toBe(0)
  })

  it('defines every term the slides use, in plain words', () => {
    expect(Object.keys(GLOSSARY).sort()).toEqual(['box', 'fingerprint', 'frontier', 'ledger', 'merkle', 'root', 'sandbox', 'tiers', 'token'])
    for (const g of Object.values(GLOSSARY)) {
      expect(g.def.length).toBeLessThan(170)
      expect(g.def).not.toMatch(/Merkle Build|Multi|Build Service/i)
      // a signature says who submitted; it is never the proof
      expect(g.def).not.toMatch(/signed (claim|result|test)|accepted on (a|the) signature|attest/i)
    }
    expect(GLOSSARY.token.def).toMatch(/says who submitted it; the proof is a ledger hit or a re-run/)
  })
})

describe('fixtures carry C10', () => {
  it('prices the fixture DAG like the backend: the seed did everything, later runs reuse it', () => {
    const [seed, ...rest] = FIXTURE.experiments
    const ws = FIXTURE.workOf(seed)!
    expect(ws.rerun).toBe(ws.boxes)
    expect(ws.origins).toHaveLength(1)
    const pr = rest.find((e) => e.state === 'accepted' && e.frontier.length > 3)!
    const w = FIXTURE.workOf(pr)!
    expect(w.rerun).toBe(pr.frontier.length)
    expect(w.origins.at(-1)!.submission).toBe(pr.id)
    expect(w.secs).toBeGreaterThan(w.rerun_secs)
    expect(FIXTURE.savingsOf(pr).deploy.cadence).toEqual({ deploys: 9, days: 3.6 })
  })
})

describe('runs of several repos', () => {
  const sum = (id: string, repo: string, at: string, frontier: number, extra: Partial<MbsSubmissionSummary> = {}): MbsSubmissionSummary => ({
    id,
    repo,
    head: 'h',
    signer: 'astherath',
    state: 'accepted',
    nodes: 728,
    hits: 728 - frontier,
    frontier,
    created_at: at,
    finished_at: at,
    ...extra,
  })
  it('puts the featured repo first, then the others by their first run; a PR pushed again says so', () => {
    const subs = [
      sum('h2', 'Exowatt-Labs/hypergoose', '2026-10-28T16:27:33Z', 9, { pr: 66 }),
      sum('h1', 'Exowatt-Labs/hypergoose', '2026-10-28T16:04:26Z', 260, { pr: 66 }),
      sum('b2', 'Exowatt-Labs/bingo', '2026-10-26T06:48:32Z', 11, { pr: 61 }),
      sum('b1', 'Exowatt-Labs/bingo', '2026-10-26T06:22:23Z', 1183, { ref: 'main' }),
      sum('b3', 'Exowatt-Labs/bingo', '2026-10-26T15:08:39Z', 16, { ref: 'main' }),
      sum('d', 'Exowatt-Labs/demo', '2026-10-25T00:00:00Z', 1, { demo: true }),
    ]
    const g = repoRuns(subs, [], 'exowatt-labs/bingo')
    expect(g.map((x) => [x.repo, x.runs.map((r) => r.label)])).toEqual([
      ['Exowatt-Labs/bingo', ['First run · main', 'PR #61', 'main']],
      ['Exowatt-Labs/hypergoose', ['First run · PR #66', 'PR #66 again']],
    ])
    expect(repoRuns(null, null, 'x')).toEqual([])
  })
})

describe('reuse across repos', () => {
  const n = (name: string, kind: string, st: MbsNode['st'], k = name): MbsNode => ({ k, name, kind, st })
  // hypergoose PR #66's first run in miniature: libraries and their build scripts bingo had verified,
  // its own crates, lint and proofs, a library bingo never used, and chrono built with other features
  const NODES: MbsNode[] = [
    n('rustc:serde:opt-level=1', 'rustc', 'hit', 'a'),
    n('rustc:serde:opt-level=3', 'rustc', 'hit', 'b'),
    n('rustc:chrono:opt-level=1', 'rustc', 'hit', 'c'),
    n('rustc:build_script_build:opt-level=1', 'rustc', 'hit', 'd'),
    n('run:$TARGET/debug/build/serde-1/out', 'build-run', 'hit', 'e'),
    n('rustc:chrono:opt-level=1', 'rustc', 'ok', 'f'),
    n('rustc:axum:opt-level=1', 'rustc', 'ok', 'g'),
    n('rustc:hypergoose:embed-bitcode=no', 'rustc', 'ok', 'h'),
    n('rustc:hg_core:embed-bitcode=no', 'rustc', 'ok', 'i'),
    n('clippy:hypergoose:embed-bitcode=no', 'clippy', 'ok', 'j'),
    n('verus:hg-core', 'verus', 'ok', 'k'),
    n('fmt:hg-core', 'fmt', 'ok', 'l'),
    n('rustc:build_script_build:opt-level=1', 'rustc', 'ok', 'm'),
    n('run:$TARGET/debug/build/libm-2/out', 'build-run', 'ok', 'o'),
  ]
  const W: MbsWork = {
    ...WORK,
    boxes: NODES.length,
    origins: [
      { submission: 'seed', repo: 'Exowatt-Labs/bingo', ref: 'main', at: '2026-10-26T06:22:23Z', boxes: 5 },
      { submission: 'hg', repo: 'Exowatt-Labs/hypergoose', pr: 66, at: '2026-10-28T16:04:26Z', boxes: 9 },
    ],
  }
  const self = { id: 'hg', repo: 'Exowatt-Labs/hypergoose' }

  it('splits what the other repo verified from what re-ran, and why', () => {
    expect(crossReuse(NODES, W, self)).toEqual({
      repo: 'hypergoose',
      from: 'bingo',
      nodes: 14,
      reused: 5,
      libCompiles: 3,
      libraries: 2,
      buildScripts: 2,
      otherReused: 0,
      rerun: 9,
      own: 2,
      checks: 3,
      libsNew: 1,
      libsOther: 1,
      buildRerun: 2,
      example: 'chrono',
    })
  })

  it('says nothing when the reused boxes are not all another repo\'s', () => {
    expect(crossReuse(NODES, { ...W, origins: [{ ...W.origins[0], repo: 'Exowatt-Labs/hypergoose' }, W.origins[1]] }, self)).toBeNull()
    expect(crossReuse(NODES, { ...W, origins: [{ ...W.origins[0], boxes: 4 }, W.origins[1]] }, self)).toBeNull()
    expect(crossReuse(null, W, self)).toBeNull()
  })
})

describe('tests are boxes', () => {
  it('maps the test kinds to a Tests stage', () => {
    expect(kindInfo('testlist').stage).toBe('tests')
    expect(kindInfo('test').stage).toBe('tests')
    const v = stageWork({
      ...WORK,
      kinds: [...WORK.kinds, { kind: 'testlist', boxes: 5, timed: 5, secs: 4, rerun: 1, rerun_secs: 1 }, { kind: 'test', boxes: 5, timed: 5, secs: 600, rerun: 1, rerun_secs: 120 }],
    })!
    const t = v.stages.find((s) => s.id === 'tests')!
    expect(t).toMatchObject({ label: 'Tests', boxes: 10, secs: 604, rerun: 2, rerunSecs: 121 })
    // after proofs, before plan
    expect(v.stages.map((s) => s.id)).toEqual(['compile', 'build', 'lint', 'proofs', 'tests', 'plan'])
  })

  it('joins a run\'s tests block to its test boxes: re-ran on our machines or from the ledger', () => {
    const run = (name: string, list: string, test: string, extra = {}) => ({
      name,
      package: 'hypergoose',
      target: 'e2e',
      expected: 7,
      passed: 7,
      ignored: 0,
      repeat: 1,
      concurrency: 1,
      services: ['postgres'],
      testlist: list,
      test,
      spec: 's',
      names: [],
      names_truncated: false,
      ...extra,
    })
    const v = {
      ...SUB,
      id: 'hg',
      repo: 'Exowatt-Labs/hypergoose',
      pr: 68,
      tests: { runs: [run('all', 'aaaaaaaaaaaa1111', 'bbbbbbbbbbbb2222'), run('j6x20', 'cccccccccccc3333', 'dddddddddddd4444', { repeat: 20, test_proof: 'ledger' })], expected: 14, passed: 14, root: 'r' },
    } as MbsSubmission
    const nodes: MbsNode[] = [
      { k: 'aaaaaaaaaaaa', name: 'testlist:e2e', kind: 'testlist', st: 'hit' },
      { k: 'bbbbbbbbbbbb', name: 'test:all', kind: 'test', st: 'ok', secs: 312.5 },
      { k: 'dddddddddddd', name: 'test:j6x20', kind: 'test', st: 'hit' },
    ]
    const t = testBoxes(v, nodes)!
    expect(t).toMatchObject({ repo: 'hypergoose', pr: 68, expected: 14, passed: 14, rerun: 1, ledger: 1, listsLedger: 1 })
    expect(testsLine(t)).toBe('tests 14/14: 1 re-run, 1 ledger')
    expect(testsLine({ ...t, rerun: 2, ledger: 0 })).toBe('tests 14/14 re-run')
    expect(testsLine({ ...t, rerun: 0, ledger: 2 })).toBe('tests 14/14 (ledger)')
    expect(t.runs).toEqual([
      { name: 'all', expected: 7, passed: 7, repeat: 1, test: 't2', list: 'ledger', secs: 312.5 },
      { name: 'j6x20', expected: 7, passed: 7, repeat: 20, test: 'ledger', list: null, secs: null },
    ])
    expect(testBoxes(SUB, nodes)).toBeNull()
  })
})
