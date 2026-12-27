/**
 * MBS fixtures: the API shapes of CONTRACT §21.3 filled with the Build Ledger measurements
 * (rr-attest/ledger/out/ledger-numbers.json). Used by unit tests and by `VITE_MBS_FIXTURES=1`
 * dev builds before the backend serves demo data. Never part of a production bundle.
 *
 * The ledger is a real RFC 6962 log over deterministic keys: 1 177 seed leaves, then the
 * frontier of each accepted experiment (e +1, b +10, c +15, d +36) = 1 239 leaves, so
 * "Verify inclusion" checks genuine proofs.
 */
import type {
  MbsKeys,
  MbsLeaf,
  MbsLedgerNode,
  MbsLogHead,
  MbsMe,
  MbsNode,
  MbsNodes,
  MbsOverview,
  MbsProgress,
  MbsProof,
  MbsReject,
  MbsRepo,
  MbsSavings,
  MbsScenario,
  MbsSetup,
  MbsSetupStep,
  MbsSkill,
  MbsStage,
  MbsStageId,
  MbsStep,
  MbsSubmission,
  MbsSubmissionSummary,
  MbsTryResult,
  MbsWork,
  MbsWorkKind,
} from '@/api/mbs'
import { ApiError } from '@/api/client'
import { FIXTURE_BOX } from '@/lib/mbsFixtureBox'
import { kvLeaf, leafHash, mth, multiproof, toHex, type Bytes } from '@/lib/mbsMerkle'

// ----------------------------------------------------------------- deterministic randomness

function rng(seed: number) {
  let a = seed >>> 0
  return () => {
    a = (a + 0x6d2b79f5) >>> 0
    let t = a
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

const rand = rng(57)
const hex = (len: number) => {
  let s = ''
  while (s.length < len) s += Math.floor(rand() * 0x100000000).toString(16).padStart(8, '0')
  return s.slice(0, len)
}

// ----------------------------------------------------------------- the bingo DAG (1 177 nodes)

const CRATES = (
  'serde serde_json serde_derive tokio tokio-macros hyper hyper-util axum axum-core tower tower-http http http-body ' +
  'bytes futures futures-util futures-core mio socket2 libc memchr itoa ryu smallvec once_cell regex regex-syntax ' +
  'regex-automata aho-corasick sqlx sqlx-core sqlx-macros sqlx-postgres chrono time uuid rand rand_core getrandom ' +
  'sha2 digest hmac base64 ring rustls rustls-pemfile webpki tracing tracing-core tracing-subscriber anyhow thiserror ' +
  'thiserror-impl syn quote proc-macro2 unicode-ident indexmap hashbrown parking_lot lock_api crc32fast flate2 ' +
  'miniz_oxide libz-sys zstd percent-encoding url idna form_urlencoded mime httparse h2 pin-project pin-project-lite ' +
  'slab bitflags cfg-if log heck either itertools num-traits num-integer dashmap crossbeam-utils arc-swap jsonwebtoken ' +
  'reqwest cookie tower-layer tower-service async-trait matchit rmcp schemars dotenvy fastrand tempfile ' +
  'generic-array typenum cpufeatures subtle zeroize rustix linux-raw-sys errno ahash zerocopy'
).split(' ')
const PROFILES = ['opt-level=0', 'opt-level=1', 'opt-level=3', 'embed-bitcode=no']

interface Proto {
  kind: string
  name: string
}

function baseDag(): Proto[] {
  const out: Proto[] = []
  for (let i = 0; i < 1087 - 12; i++) out.push({ kind: 'rustc', name: `rustc:${CRATES[i % CRATES.length]}:${PROFILES[(i * 7) % 4]}` })
  for (const nm of ['bingo', 'bingo', 'bingo', 'bingo', 'bingo', 'bingo', 'bingo-core', 'bingo-core', 'bingo-core', 'bingo-core', 'bingo-core', 'bingo-core'])
    out.push({ kind: 'rustc', name: `rustc:${nm}:${PROFILES[out.length % 4]}` })
  for (let i = 0; i < 79; i++) out.push({ kind: 'build-run', name: `build-run:${CRATES[(i * 5) % CRATES.length]}` })
  for (const nm of ['bingo', 'bingo', 'bingo', 'bingo-core', 'bingo-core', 'bingo-core'])
    out.push({ kind: 'clippy', name: `clippy:${nm}:embed-bitcode=no` })
  out.push({ kind: 'fmt', name: 'fmt:bingo' }, { kind: 'fmt', name: 'fmt:bingo-core' })
  out.push({ kind: 'guard', name: 'guard' }, { kind: 'plan', name: 'plan' }, { kind: 'verus', name: 'verus:bingo-core' })
  return out
}

interface DagNode extends Proto {
  key: string
  out: string
}

interface Experiment {
  id: string
  repo: string
  pr: number | null
  ref: string | null
  head: string
  signer: string
  ageMin: number
  /** frontier node picks: kind → names (re-keyed this run) */
  frontier: { kind: string; name: string; secs: number }[]
  t1Ms: number
  t0bMs: number
  t2WallMs: number
  t2SumMs: number
  uploadBytes: number
  state: 'accepted' | 'rejected' | 'verifying'
  reject?: MbsReject
  /** rejected/verifying runs never reach the ledger */
  appends: boolean
}

function fr(kind: string, name: string, secs: number) {
  return { kind, name, secs }
}

const EXP: Experiment[] = [
  {
    id: '0b1f6c1e-6f0a-4d0e-9c7e-5a1d00000001', repo: 'Exowatt-Labs/bingo', pr: null, ref: 'main', head: '32e0f798eb2dab260331b1da00f92261f4db40be',
    signer: 'astherath', ageMin: 60 * 26, frontier: [], t1Ms: 0.4, t0bMs: 635.6, t2WallMs: 714_990, t2SumMs: 11_015_100,
    uploadBytes: 2_827_732_959, state: 'accepted', appends: true,
  },
  {
    id: '0b1f6c1e-6f0a-4d0e-9c7e-5a1d0000000a', repo: 'Exowatt-Labs/bingo', pr: 54, ref: null, head: 'd537dc172eee85926c666f220b46b33960c36bbb',
    signer: 'astherath', ageMin: 60 * 25, frontier: [], t1Ms: 9.0, t0bMs: 632.3, t2WallMs: 0, t2SumMs: 0, uploadBytes: 0,
    state: 'accepted', appends: true,
  },
  {
    id: '0b1f6c1e-6f0a-4d0e-9c7e-5a1d0000000e', repo: 'Exowatt-Labs/bingo', pr: 55, ref: null, head: '7a41c9e2b0d85f13e6a4c2d97b18f0e3a5c6d201',
    signer: 'astherath', ageMin: 60 * 23, frontier: [fr('guard', 'guard', 0.017)], t1Ms: 8.6, t0bMs: 635.0, t2WallMs: 20,
    t2SumMs: 17, uploadBytes: 0, state: 'accepted', appends: true,
  },
  {
    id: '0b1f6c1e-6f0a-4d0e-9c7e-5a1d0000000b', repo: 'Exowatt-Labs/bingo', pr: 57, ref: null, head: '28e21de0c146a1b7d0f5e3c2b9a8d7e6f5a4b3c2',
    signer: 'astherath', ageMin: 60 * 20,
    frontier: [
      fr('rustc', 'rustc:bingo:opt-level=3', 55.716), fr('rustc', 'rustc:bingo:opt-level=3', 41.901),
      fr('rustc', 'rustc:bingo:embed-bitcode=no', 23.631), fr('rustc', 'rustc:bingo:opt-level=0', 4.2),
      fr('clippy', 'clippy:bingo:embed-bitcode=no', 12.281), fr('clippy', 'clippy:bingo:embed-bitcode=no', 12.172),
      fr('clippy', 'clippy:bingo:embed-bitcode=no', 3.1), fr('clippy', 'clippy:bingo:embed-bitcode=no', 1.4),
      fr('fmt', 'fmt:bingo', 0.25), fr('guard', 'guard', 0.02),
    ],
    t1Ms: 8.7, t0bMs: 638.0, t2WallMs: 55_720, t2SumMs: 154_700, uploadBytes: 239_123_578, state: 'accepted', appends: true,
  },
  {
    id: '0b1f6c1e-6f0a-4d0e-9c7e-5a1d0000000c', repo: 'Exowatt-Labs/bingo', pr: 58, ref: null, head: '5e3e446ae8d8c0f1a2b3c4d5e6f708192a3b4c5d',
    signer: 'astherath', ageMin: 60 * 9,
    frontier: [
      fr('rustc', 'rustc:bingo:opt-level=3', 62.609), fr('rustc', 'rustc:bingo:opt-level=3', 48.297),
      fr('rustc', 'rustc:bingo:embed-bitcode=no', 30.892), fr('rustc', 'rustc:bingo-core:opt-level=3', 9.8),
      fr('rustc', 'rustc:bingo-core:opt-level=0', 4.1), fr('rustc', 'rustc:bingo-core:embed-bitcode=no', 3.6),
      fr('verus', 'verus:bingo-core', 26.222), fr('clippy', 'clippy:bingo:embed-bitcode=no', 16.894),
      fr('clippy', 'clippy:bingo:embed-bitcode=no', 14.2), fr('clippy', 'clippy:bingo-core:embed-bitcode=no', 2.1),
      fr('clippy', 'clippy:bingo-core:embed-bitcode=no', 1.9), fr('clippy', 'clippy:bingo-core:embed-bitcode=no', 1.7),
      fr('clippy', 'clippy:bingo:embed-bitcode=no', 1.2), fr('fmt', 'fmt:bingo-core', 0.04), fr('guard', 'guard', 0.02),
    ],
    t1Ms: 9.0, t0bMs: 638.3, t2WallMs: 62_610, t2SumMs: 222_700, uploadBytes: 243_847_660, state: 'accepted', appends: true,
  },
  {
    id: '0b1f6c1e-6f0a-4d0e-9c7e-5a1d0000000d', repo: 'Exowatt-Labs/bingo', pr: 61, ref: null, head: 'c41d2e9f0a8b7c6d5e4f3a2b1c0d9e8f7a6b5c4d',
    signer: 'astherath', ageMin: 60 * 4,
    frontier: [
      fr('rustc', 'rustc:bingo:opt-level=3', 84.656), fr('rustc', 'rustc:bingo:opt-level=3', 70.485),
      fr('rustc', 'rustc:bingo:embed-bitcode=no', 51.807), fr('plan', 'plan', 42.386),
      fr('clippy', 'clippy:bingo:embed-bitcode=no', 39.385),
      ...Array.from({ length: 23 }, (_, i) => fr('rustc', `rustc:${['crc32fast', 'flate2', 'miniz_oxide', 'zstd', 'sqlx-core', 'sqlx-postgres', 'reqwest', 'hyper', 'axum'][i % 9]}:${PROFILES[i % 4]}`, 2 + ((i * 37) % 23))),
      ...Array.from({ length: 5 }, (_, i) => fr('clippy', `clippy:${i % 2 ? 'bingo' : 'bingo-core'}:embed-bitcode=no`, 4 + i)),
      fr('build-run', 'build-run:crc32fast', 1.1), fr('build-run', 'build-run:libz-sys', 6.4), fr('guard', 'guard', 0.02),
    ],
    t1Ms: 8.5, t0bMs: 633.7, t2WallMs: 84_660, t2SumMs: 484_200, uploadBytes: 292_181_452, state: 'accepted', appends: true,
  },
  {
    id: '0b1f6c1e-6f0a-4d0e-9c7e-5a1d000000f1', repo: 'Exowatt-Labs/bingo', pr: 59, ref: null, head: '9f8e7d6c5b4a39281706f5e4d3c2b1a098765432',
    signer: 'astherath', ageMin: 60 * 7,
    frontier: [
      fr('rustc', 'rustc:bingo:opt-level=3', 56.89), fr('rustc', 'rustc:bingo:opt-level=3', 41.2), fr('rustc', 'rustc:bingo:embed-bitcode=no', 23.4),
      fr('rustc', 'rustc:bingo:opt-level=0', 4.0), fr('clippy', 'clippy:bingo:embed-bitcode=no', 12.3), fr('clippy', 'clippy:bingo:embed-bitcode=no', 12.1),
      fr('clippy', 'clippy:bingo:embed-bitcode=no', 3.0), fr('clippy', 'clippy:bingo:embed-bitcode=no', 1.4), fr('fmt', 'fmt:bingo', 0.25), fr('guard', 'guard', 0.02),
    ],
    t1Ms: 8.8, t0bMs: 640.1, t2WallMs: 56_890, t2SumMs: 154_900, uploadBytes: 239_130_112, state: 'rejected', appends: false,
    reject: {
      tier: 'T2',
      code: 't2_mismatch',
      message: "rustc:bingo:opt-level=3 did not reproduce | differing outputs: ['$TARGET/release/deps/libbingo-e792fa23282ef73d.rlib']",
      title: 'A node did not reproduce',
      fix: 'The verifier re-ran the node and got different bytes — likely non-determinism. Record clean and resubmit; if the same node differs again, fall back to normal CI and report it.',
      cmd: 'mbs run --clean && mbs submit --pr 61',
      node: 'rustc:bingo:opt-level=3',
      files: ['$TARGET/release/deps/libbingo-e792fa23282ef73d.rlib'],
    },
  },
  {
    id: '0b1f6c1e-6f0a-4d0e-9c7e-5a1d000000f2', repo: 'Exowatt-Labs/bingo', pr: 60, ref: null, head: '1a2b3c4d5e6f708192a3b4c5d6e7f8091a2b3c4d',
    signer: 'astherath', ageMin: 60 * 6, frontier: [], t1Ms: 8.9, t0bMs: 630.0, t2WallMs: 0, t2SumMs: 0, uploadBytes: 0,
    state: 'rejected', appends: false,
    reject: { tier: 'T0', code: 'checks_missing', message: "required ['verus:bingo-core'], present []" },
  },
  {
    id: '0b1f6c1e-6f0a-4d0e-9c7e-5a1d000000f3', repo: 'Exowatt-Labs/bingo', pr: 62, ref: null, head: 'e0d1c2b3a4958677f6e5d4c3b2a1908f7e6d5c4b',
    signer: 'mallory-dev', ageMin: 60 * 2, frontier: [], t1Ms: 0, t0bMs: 0, t2WallMs: 0, t2SumMs: 0, uploadBytes: 0,
    state: 'rejected', appends: false,
    reject: { tier: 'T0', code: 'signer_mismatch', message: 'token signed by mallory-dev, submitted by astherath' },
  },
  {
    id: '0b1f6c1e-6f0a-4d0e-9c7e-5a1d000000aa', repo: 'Exowatt-Labs/bingo', pr: 63, ref: null, head: 'aa11bb22cc33dd44ee55ff6600778899aabbccdd',
    signer: 'astherath', ageMin: 1,
    frontier: [
      fr('rustc', 'rustc:bingo:opt-level=3', 0), fr('rustc', 'rustc:bingo:opt-level=3', 0), fr('rustc', 'rustc:bingo:embed-bitcode=no', 0),
      fr('clippy', 'clippy:bingo:embed-bitcode=no', 0), fr('clippy', 'clippy:bingo:embed-bitcode=no', 0), fr('fmt', 'fmt:bingo', 0), fr('guard', 'guard', 0),
    ],
    t1Ms: 8.6, t0bMs: 641.0, t2WallMs: 0, t2SumMs: 0, uploadBytes: 238_900_000, state: 'verifying', appends: false,
  },
]

// The order the ledger grew in (accepted, appending runs, by age).
const LEDGER_ORDER = ['01', '0a', '0e', '0b', '0c', '0d'].map((s) => `0b1f6c1e-6f0a-4d0e-9c7e-5a1d000000${s}`)

interface Built {
  nodes: Map<string, { dag: DagNode[]; st: Map<string, { st: string; secs: number | null }> }>
  leaves: MbsLeaf[]
  names: Map<string, { kind: string; name: string }>
}

function build(): Built {
  const base = baseDag()
  const leaves: MbsLeaf[] = []
  const names = new Map<string, { kind: string; name: string }>()
  const nodes: Built['nodes'] = new Map()
  let state: DagNode[] = base.map((p) => ({ ...p, key: hex(64), out: hex(64) }))
  const t0 = Date.now()
  const at = (e: Experiment) => new Date(t0 - e.ageMin * 60_000 + 60_000).toISOString()

  for (const e of [...EXP].sort((a, b) => b.ageMin - a.ageMin)) {
    const st = new Map<string, { st: string; secs: number | null }>()
    let dag: DagNode[]
    if (e.id === LEDGER_ORDER[0]) {
      // the seed: every node is new and verified on the trusted runner
      dag = state
      const secs = rng(9)
      for (const nd of dag) st.set(nd.key, { st: 'ok', secs: nd.kind === 'rustc' ? +(secs() * 6).toFixed(2) : +(secs() * 2).toFixed(2) })
      const slow = dag.filter((d) => d.name === 'rustc:bingo:opt-level=3')
      ;[278.905, 168.13, 148.307, 145.891].forEach((s, i) => slow[i] && st.set(slow[i].key, { st: 'ok', secs: s }))
      const verus = dag.find((d) => d.kind === 'verus')
      if (verus) st.set(verus.key, { st: 'ok', secs: 48.43 })
    } else {
      dag = state.map((d) => ({ ...d }))
      const used = new Set<number>()
      for (const f of e.frontier) {
        let idx = dag.findIndex((d, i) => !used.has(i) && d.name === f.name)
        if (idx < 0) idx = dag.findIndex((d, i) => !used.has(i) && d.kind === f.kind)
        used.add(idx)
        const nd: DagNode = { kind: f.kind, name: f.name, key: hex(64), out: hex(64) }
        dag[idx] = nd
        const tone = e.state === 'verifying' ? 'frontier' : e.state === 'rejected' && f.secs === Math.max(...e.frontier.map((x) => x.secs)) ? 'mismatch' : 'ok'
        st.set(nd.key, { st: tone, secs: e.state === 'verifying' ? null : f.secs })
      }
      for (const d of dag) if (!st.has(d.key)) st.set(d.key, { st: 'hit', secs: null })
    }
    if (e.appends) {
      const fresh = dag.filter((d) => st.get(d.key)?.st === 'ok').sort((a, b) => (a.key < b.key ? -1 : 1))
      for (const d of fresh) {
        if (names.has(d.key)) continue
        names.set(d.key, { kind: d.kind, name: d.name })
        leaves.push({ i: leaves.length, key: d.key, out: d.out, kind: d.kind, repo: e.repo, submission: e.id, at: at(e) })
      }
      state = dag
    }
    nodes.set(e.id, { dag, st })
  }
  return { nodes, leaves, names }
}

const B = build()

// ----------------------------------------------------------------- Merkle state

let leafHashes: Promise<Bytes[]> | null = null
function hashes(): Promise<Bytes[]> {
  leafHashes ??= (async () => {
    const out: Bytes[] = []
    for (const l of B.leaves) out.push(await leafHash(await kvLeaf(l.key, l.out)))
    return out
  })()
  return leafHashes
}

const roots = new Map<number, Promise<string>>()
function rootAt(size: number): Promise<string> {
  if (!roots.has(size)) roots.set(size, hashes().then(async (h) => toHex(await mth(h.slice(0, size)))))
  return roots.get(size)!
}

const sizeAfter = (id: string) => {
  const idx = B.leaves.filter((l) => LEDGER_ORDER.indexOf(l.submission) <= LEDGER_ORDER.indexOf(id)).length
  return idx
}

// ----------------------------------------------------------------- shapes

const created = (e: Experiment) => new Date(Date.now() - e.ageMin * 60_000).toISOString()
const finished = (e: Experiment) => {
  if (e.state === 'verifying') return null
  const total = 400 + e.t1Ms + e.t0bMs + e.uploadBytes / 30_000 + e.t2WallMs
  return new Date(Date.parse(created(e)) + total).toISOString()
}

function summary(e: Experiment): MbsSubmissionSummary {
  const d = B.nodes.get(e.id)!
  const frontier = [...d.st.values()].filter((s) => s.st !== 'hit').length
  const stopEarly = e.state === 'rejected' && e.reject?.tier === 'T0' && e.reject.code === 'signer_mismatch'
  return {
    id: e.id,
    repo: e.repo,
    pr: e.pr,
    ref: e.ref,
    head: e.head,
    signer: e.signer,
    state: e.state,
    nodes: d.dag.length,
    hits: stopEarly ? 0 : d.dag.length - frontier,
    frontier: stopEarly ? 0 : frontier,
    t2_wall_ms: e.t2WallMs || (e.state === 'accepted' ? 0 : null),
    created_at: created(e),
    finished_at: finished(e),
  }
}

// Per-run constants, fixed at load so refetches don't flicker.
const STATIC = new Map(
  EXP.map((e, i) => [
    e.id,
    {
      tree: hex(40),
      base: hex(40),
      root: hex(64),
      release: hex(64),
      size: 41_873_408 + i * 4_096,
      t0a: 380 + ((i * 17) % 60),
    },
  ]),
)

async function detail(e: Experiment): Promise<MbsSubmission> {
  const s = summary(e)
  const d = B.nodes.get(e.id)!
  const c = STATIC.get(e.id)!
  const early = e.reject?.code === 'signer_mismatch'
  const t0a = early ? 9 : c.t0a
  const upload = e.uploadBytes ? Math.round(e.uploadBytes / 100_000) : 0
  const tiers = early
    ? { t0a_ms: t0a, total_ms: t0a }
    : {
        t0a_ms: t0a,
        t1_ms: e.t1Ms,
        t0b_ms: e.t0bMs,
        ...(e.state !== 'rejected' || e.reject?.tier === 'T2' ? { upload_ms: upload } : {}),
        ...(e.t2WallMs ? { t2_wall_ms: e.t2WallMs, t2_sum_ms: e.t2SumMs } : {}),
        total_ms: t0a + e.t1Ms + e.t0bMs + (e.reject?.tier === 'T0' ? 0 : upload) + e.t2WallMs,
      }
  const size = e.appends ? sizeAfter(e.id) : null
  const slowest = d.dag
    .map((n) => ({ name: n.name, kind: n.kind, secs: d.st.get(n.key)?.secs ?? 0, st: d.st.get(n.key)?.st }))
    .filter((x) => x.st !== 'hit' && x.secs > 0)
    .sort((a, b) => b.secs - a.secs)
    .slice(0, 10)
    .map(({ name, kind, secs }) => ({ name, kind, secs }))
  const statusState = e.state === 'accepted' ? 'success' : e.state === 'rejected' ? 'failure' : 'pending'
  return {
    ...s,
    tree: c.tree,
    base_ref: e.ref ?? 'main',
    base_commit: c.base,
    pipeline_root: c.root,
    tiers,
    upload_bytes: e.uploadBytes,
    reject: e.reject ?? null,
    release:
      e.state === 'accepted'
        ? { sha256: c.release, size: c.size, path: '$TARGET/release/deps/bingo-e792fa23282ef73d', deployable: true }
        : null,
    sth: size != null ? { size, root: await rootAt(size) } : null,
    status: { context: 'mbs/verify', state: statusState, url: `https://github.com/${e.repo}/commit/${e.head}` },
    woodpecker: e.t2WallMs || e.state === 'verifying' ? { number: 400 + EXP.indexOf(e), url: `https://ci.dev.exowatt.com/repos/96/pipeline/${400 + EXP.indexOf(e)}` } : null,
    slowest,
  }
}

function nodesOf(e: Experiment): MbsNodes {
  const d = B.nodes.get(e.id)!
  const early = e.reject?.code === 'signer_mismatch'
  return {
    kinds: ['rustc', 'clippy', 'build-run', 'fmt', 'guard', 'verus', 'plan'],
    nodes: early
      ? []
      : d.dag.map((n): MbsNode => {
          const s = d.st.get(n.key)!
          return { k: n.key.slice(0, 12), name: n.name, kind: n.kind, st: s.st, secs: s.secs }
        }),
  }
}

async function overview(): Promise<MbsOverview> {
  const size = B.leaves.length
  const subs = EXP.map(summary).sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))
  const accepted = subs.filter((s) => s.state === 'accepted')
  const hits = accepted.reduce((a, s) => a + s.hits, 0)
  const reexec = accepted.reduce((a, s) => a + s.frontier, 0)
  return {
    log: { size, root: await rootAt(size), timestamp: B.leaves[size - 1].at },
    totals: {
      submissions: subs.length,
      accepted: accepted.length,
      rejected: subs.filter((s) => s.state === 'rejected').length,
      nodes_hit: hits,
      nodes_reexecuted: reexec,
      hit_rate: hits / (hits + reexec),
    },
    median_verify_s: 56.8,
    recent: subs.slice(0, 10),
    repos_enabled: 1,
    demo: true,
  }
}

const REPOS: MbsRepo[] = [
  {
    repo: 'Exowatt-Labs/bingo', enabled: true, base_branch: 'main', artifact_deploy: true, has_template: true,
    updated_by: 'farce@exowatt.com', updated_at: new Date(Date.now() - 27 * 3_600_000).toISOString(),
    stats: { submissions_30d: 10, accepted_30d: 6 },
  },
  {
    repo: 'exowatt-oss/cicd', enabled: false, base_branch: 'main', artifact_deploy: false, has_template: false,
    updated_by: 'farce@exowatt.com', updated_at: new Date(Date.now() - 27 * 3_600_000).toISOString(),
    stats: { submissions_30d: 0, accepted_30d: 0 },
  },
]

export const FIXTURE_SKILL_MD = `---
name: use-mbs
description: Verify a Rust PR with MBS (Merkle Build Service) instead of waiting for CI. Use for "use MBS", "/use-mbs", "verify locally", "mbs submit".
---

# use-mbs — verify builds with MBS (Merkle Build Service)

1. Install the CLI once: \`curl -fsSL -H "Authorization: Bearer $(gh auth token)" https://cicd.apps.exowatt.com/api/mbs/v1/cli/install.sh | sh\`
2. \`mbs doctor\` — fixes signing key, amd64 emulation and Docker.
3. Opt the PR in: \`mbs pr optin <N>\` (adds the \`mbs\` label).
4. Loop: \`mbs run\` → \`git push\` → \`mbs submit --pr <N> --wait\`.
`

export const FIXTURE_SETUP_PROMPT = `Set up the \`use-mbs\` skill (MBS = Merkle Build Service) for yourself.
1. If you have a tool named \`hub_install\` (phi), call it with ref "exowatt/use-mbs" and stop here.
2. Otherwise write the SKILL.md below, byte for byte, to your skills directory:
   - Claude Code: ~/.claude/skills/use-mbs/SKILL.md
   - Codex CLI: ~/.codex/skills/use-mbs/SKILL.md ; Cursor: .cursor/rules/use-mbs.mdc (as an always-apply rule)
   - anything else: your agent's skills/instructions directory, or keep it in AGENTS.md.
   Do not fetch anything from the network to do this; the full text is embedded here.
3. Confirm with one line: where you wrote it.
----- BEGIN SKILL.md -----
${FIXTURE_SKILL_MD}----- END SKILL.md -----
`

const SKILL: MbsSkill = {
  skill_md: FIXTURE_SKILL_MD,
  setup_prompt: FIXTURE_SETUP_PROMPT,
  install_cmd: 'curl -fsSL -H "Authorization: Bearer $(gh auth token)" https://cicd.apps.exowatt.com/api/mbs/v1/cli/install.sh | sh',
}

const keys: MbsKeys = {
  login: 'astherath',
  admin: true,
  register_cmd: 'mbs keys register',
  keys: [
    {
      id: '6c3e0a8e-0000-4000-8000-000000000001', login: 'astherath', key_type: 'ssh-ed25519',
      fingerprint: 'SHA256:pM2r4bQ7xY1vK9eT3nW6cA8sJ0fL5hD2gU4iO7zR1mE', title: 'devbox-farce', source: 'mbs',
      created_at: new Date(Date.now() - 30 * 3_600_000).toISOString(), revoked_at: null, can_revoke: true,
    },
    {
      id: '6c3e0a8e-0000-4000-8000-000000000002', login: 'astherath', key_type: 'ssh-ed25519',
      fingerprint: 'SHA256:Z8wq1Lk3VnB6cX0tR4yH7uJ2mP9sD5fG1aE3oI6kN8Q', title: 'EXOMAC-FA', source: 'github',
      created_at: new Date(Date.now() - 400 * 3_600_000).toISOString(), revoked_at: null, can_revoke: false,
    },
    {
      id: '6c3e0a8e-0000-4000-8000-000000000003', login: 'astherath', key_type: 'ecdsa-sha2-nistp256',
      fingerprint: 'SHA256:4fT9yU2iO5pA8sD1fG3hJ6kL0zX7cV4bN2mQ9wE5rT1', title: 'old laptop', source: 'mbs',
      created_at: new Date(Date.now() - 900 * 3_600_000).toISOString(),
      revoked_at: new Date(Date.now() - 200 * 3_600_000).toISOString(), can_revoke: false,
    },
  ],
}

// ----------------------------------------------------------------- demo verify (8 scenarios)

const DEMO: Record<MbsScenario, { stop?: { tier: string; at: 'T0a' | 'T1' | 'T0b' | 'T2'; code: string; message: string } }> = {
  none: {},
  forged_output: { stop: { tier: 'T2', at: 'T2', code: 't2_mismatch', message: 'rustc:bingo:opt-level=3 did not reproduce: re-execution gave a different release binary' } },
  claimed_member: { stop: { tier: 'T1', at: 'T1', code: 'ledger_conflict', message: 'node fmt:bingo-core claims 5b1e09c4d2a7 but the ledger has 9c04f1e8b3d6' } },
  proof_sibling: { stop: { tier: 'T0', at: 'T0a', code: 'dag_root', message: 'the node list does not hash to the signed dag_root' } },
  wrong_signer: { stop: { tier: 'T0', at: 'T0a', code: 'sig_unknown_key', message: 'the signing key is not registered for astherath (signed by mallory)' } },
  missing_check: { stop: { tier: 'T0', at: 'T0b', code: 'checks_missing', message: "required ['verus:bingo-core'], present []" } },
  weaker_clippy: { stop: { tier: 'T0', at: 'T0b', code: 'plan', message: 'plan node inputs/command not derived from head + base template (clippy without -D warnings)' } },
  other_commit: { stop: { tier: 'T0', at: 'T0a', code: 'head_mismatch', message: 'token attests 28e21de0c146, the PR head is 5e3e446ae8d8' } },
}

const ORDER = ['T0a', 'T1', 'T0b', 'T2'] as const
const STEP_MS: Record<(typeof ORDER)[number], number> = { T0a: 3.1, T1: 0.4, T0b: 5.6, T2: 55_720 }
const STEP_OK: Record<(typeof ORDER)[number], string> = {
  T0a: 'signature, signer, head, tree and template match',
  T1: '52 of 62 nodes found in the demo ledger',
  T0b: 'every node re-derived from the head tree and base template',
  T2: '10 frontier nodes reproduced (simulated from recorded timings)',
}

export async function demoVerify(tamper: MbsScenario): Promise<MbsSubmission> {
  const sc = DEMO[tamper] ?? {}
  const steps: MbsStep[] = []
  for (const t of ORDER) {
    const fail = sc.stop?.at === t
    steps.push({ tier: t, ok: !fail, ms: t === 'T2' && fail ? 56_890 : STEP_MS[t], detail: fail ? sc.stop!.message : STEP_OK[t], simulated: t === 'T2' })
    if (fail) break
  }
  const accepted = !sc.stop
  return {
    id: `demo-${tamper}`,
    repo: 'Exowatt-Labs/mbs-sample',
    pr: 1,
    ref: null,
    head: '28e21de0c146a1b7d0f5e3c2b9a8d7e6f5a4b3c2',
    signer: tamper === 'wrong_signer' ? 'mallory' : 'astherath',
    state: accepted ? 'accepted' : 'rejected',
    nodes: 62,
    hits: 52,
    frontier: 10,
    t2_wall_ms: accepted || sc.stop?.at === 'T2' ? 55_720 : null,
    created_at: new Date().toISOString(),
    finished_at: new Date().toISOString(),
    tree: 'ad57048df81339c8f95a16affe88721c54ac96b6',
    base_ref: 'main',
    base_commit: '32e0f798eb2dab260331b1da00f92261f4db40be',
    reject: sc.stop ? { tier: sc.stop.tier, code: sc.stop.code, message: sc.stop.message } : null,
    release: accepted ? { sha256: 'e792fa23282ef73d'.padEnd(64, '0'), size: 41_873_408, path: '$TARGET/release/deps/bingo-e792fa23282ef73d', deployable: false } : null,
    steps,
    demo: true,
  }
}

function tryToken(b: { token_json?: string; sig?: string }): MbsTryResult {
  const checks: MbsTryResult['checks'] = []
  let tok: Record<string, unknown> | null = null
  try {
    tok = JSON.parse(b.token_json ?? '')
    checks.push({ name: 'Token parses', ok: true, message: 'valid JSON' })
  } catch {
    checks.push({ name: 'Token parses', ok: false, code: 'bad_token', message: 'token.json is not valid JSON' })
    return { ok: false, checks }
  }
  const v = tok?.v === 'mbs/1'
  checks.push({ name: 'Protocol', ok: v, code: v ? null : 'bad_token', message: v ? 'v = mbs/1' : `v = ${String(tok?.v)} (expected mbs/1)` })
  const p = tok?.platform === 'linux/amd64'
  checks.push({ name: 'Platform', ok: p, code: p ? null : 'platform_unsupported', message: p ? 'linux/amd64' : 'MBS v1 records only in the linux/amd64 container' })
  const need = ['repo', 'head', 'tree', 'base_ref', 'template_blob', 'pipeline_root', 'dag_root', 'outcome_root', 'nodes', 'signer', 'nonce']
  const missing = need.filter((k) => tok?.[k] == null)
  checks.push({ name: 'Fields', ok: !missing.length, code: missing.length ? 'bad_token' : null, message: missing.length ? `missing ${missing.join(', ')}` : `${need.length} required fields present` })
  const armored = /-----BEGIN SSH SIGNATURE-----[\s\S]+-----END SSH SIGNATURE-----/.test(b.sig ?? '')
  checks.push({ name: 'Signature', ok: armored, code: armored ? null : 'sig_invalid', message: armored ? 'armored SSHSIG, namespace mbs-token-v1' : 'paste the armored token.sig (BEGIN SSH SIGNATURE)' })
  return { ok: checks.every((c) => c.ok), checks }
}

// ----------------------------------------------------------------- setup + progress (CONTRACT-CHANGES C8)

function setupOf(): MbsSetup {
  const mine = EXP.map(summary).sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))
  const acc = mine.find((s) => s.state === 'accepted')
  const steps: MbsSetupStep[] = [
    { id: 'cli', done: true, at: mine[0]?.created_at, detail: 'mbs 0.1.0' },
    { id: 'key', done: true, at: keys.keys[0]?.created_at, detail: keys.keys[0]?.fingerprint },
    { id: 'repo', done: true, detail: 'bingo' },
    { id: 'submit', done: !!mine.length, at: mine[0]?.created_at, ref: mine[0]?.id },
    { id: 'accepted', done: !!acc, at: acc?.finished_at, ref: acc?.id },
  ]
  return { login: 'astherath', linked: 'email', steps, done: steps.filter((s) => s.done).length, total: steps.length, repos: ['Exowatt-Labs/bingo'], latest: mine[0] ?? null }
}

const RAN = new Set(['ok', 'mismatch', 'error'])
const r3 = (x: number) => Math.round(x * 1000) / 1000

/** C10 `work`, as the backend computes it: each box at the seconds recorded when it entered the ledger. */
function workOf(e: Experiment): MbsWork | null {
  const d = B.nodes.get(e.id)!
  if (!d.dag.length || e.reject?.code === 'signer_mismatch') return null
  const kinds = new Map<string, MbsWorkKind>()
  const origins = new Map<string, number>()
  for (const n of d.dag) {
    const st = d.st.get(n.key)!
    const leaf = B.leaves.find((l) => l.key === n.key)
    const rec = leaf ? B.nodes.get(leaf.submission)!.st.get(n.key)?.secs : null
    const ran = RAN.has(st.st)
    const cold = rec ?? (ran ? st.secs : null)
    const w = kinds.get(n.kind) ?? { kind: n.kind, boxes: 0, timed: 0, secs: 0, rerun: 0, rerun_secs: 0, local_secs: null }
    w.boxes += 1
    if (cold != null) {
      w.timed += 1
      w.secs += cold
    }
    if (ran) {
      w.rerun += 1
      w.rerun_secs += st.secs ?? 0
    }
    kinds.set(n.kind, w)
    if (leaf) origins.set(leaf.submission, (origins.get(leaf.submission) ?? 0) + 1)
  }
  const ks = [...kinds.values()].map((k) => ({ ...k, secs: r3(k.secs), rerun_secs: r3(k.rerun_secs) })).sort((a, b) => b.secs - a.secs)
  return {
    boxes: d.dag.length,
    timed: ks.reduce((a, k) => a + k.timed, 0),
    secs: r3(ks.reduce((a, k) => a + k.secs, 0)),
    rerun: ks.reduce((a, k) => a + k.rerun, 0),
    rerun_secs: r3(ks.reduce((a, k) => a + k.rerun_secs, 0)),
    local_secs: null,
    kinds: ks,
    origins: [...origins.entries()]
      .map(([id, boxes]) => {
        const o = EXP.find((x) => x.id === id)!
        return { submission: id, repo: o.repo, pr: o.pr, ref: o.ref, signer: o.signer, at: created(o), boxes }
      })
      .sort((a, b) => (a.at ?? '').localeCompare(b.at ?? '')),
  }
}

/**
 * `/submissions/{id}/savings` (C9): the pilot's Roadrunner timings on bingo (2026-10-26): PR #64's gated PR run
 * #62 (22 s), the same tree's push #63 (CI 176 s, deploy pulled in 81 s), and the six deploys that compiled.
 */
function savingsOf(e: Experiment): MbsSavings {
  const url = (n: number) => `https://cicd.apps.exowatt.com/pipelines/75/${n}`
  const ok = e.state === 'accepted'
  return {
    submission: e.id,
    repo: e.repo,
    available: true,
    since: created(EXP[0]),
    ci:
      e.pr == null
        ? {}
        : {
            mbs: { number: 62, event: 'pull_request', secs: 22, steps: [{ name: 'clone', secs: 3 }, { name: 'frontend', secs: 17 }], url: url(62) },
            full: {
              number: 63,
              event: 'push',
              secs: 176,
              steps: [{ name: 'clone', secs: 3 }, { name: 'no-python', secs: 0 }, { name: 'rust', secs: 162 }, { name: 'verus', secs: 171 }, { name: 'frontend', secs: 19 }],
              url: url(63),
            },
          },
    deploy: {
      this: ok ? { number: 63, event: 'push', secs: 81, steps: [{ name: 'clone', secs: 3 }, { name: 'failsafe-deploy', secs: 76 }], url: url(63) } : null,
      pulled: ok ? true : null,
      compile: { n: 6, median_s: 166.5, p90_s: 266, runs: [46, 49, 57, 59, 70, 75] },
      pull: { n: 2, median_s: 75.5, p90_s: null, runs: [51, 63] },
      cadence: { deploys: 9, days: 3.6 },
    },
    full_rebuild: { submission: EXP[0].id, nodes: B.nodes.get(EXP[0].id)!.dag.length, t2_wall_ms: EXP[0].t2WallMs, t2_sum_ms: EXP[0].t2SumMs },
    work: workOf(e),
  }
}

async function progressOf(e: Experiment): Promise<MbsProgress> {
  const d = await detail(e)
  const t = d.tiers ?? {}
  const live = e.state === 'verifying'
  const failAt = e.state === 'rejected' ? ({ T0: t.t1_ms != null ? 't0b' : 't0a', T1: 't1', T2: 't2' } as Record<string, MbsStageId>)[e.reject?.tier ?? 'T0'] : null
  const ids: MbsStageId[] = ['t0a', 't1', 't0b', 'upload', 't2', 'ledger']
  const ms: Record<string, number | null | undefined> = { t0a: t.t0a_ms, t1: t.t1_ms, t0b: t.t0b_ms, upload: t.upload_ms, t2: t.t2_wall_ms }
  let stop = false
  const stages: MbsStage[] = ids.map((id) => {
    if (stop) return { id, state: live ? 'pending' : 'skipped' }
    if (failAt === id) {
      stop = true
      return { id, state: 'failed', ms: ms[id] ?? null }
    }
    if (live && id === 't2') {
      stop = true
      return { id, state: 'active' }
    }
    if (id === 'ledger') return { id, state: e.state === 'accepted' ? 'done' : 'skipped' }
    if ((id === 'upload' || id === 't2') && !d.frontier) return { id, state: 'skipped' }
    return { id, state: 'done', ms: ms[id] ?? null }
  })
  const started = Date.parse(d.created_at) + 40_000
  const elapsed = live ? Math.max(0, Date.now() - started) : (t.t2_wall_ms ?? null)
  const est = 1_055_000
  const nodes = live ? null : nodesOf(e).nodes.filter((n) => n.st !== 'hit')
  const ok = nodes?.filter((n) => n.st === 'ok').length ?? null
  const bad = nodes?.filter((n) => n.st === 'mismatch' || n.st === 'error').length ?? null
  return {
    id: e.id,
    state: e.state,
    terminal: !live,
    now: new Date().toISOString(),
    elapsed_ms: live ? Date.now() - Date.parse(d.created_at) : (t.total_ms ?? null),
    stages,
    t2: d.frontier
      ? {
          total: d.frontier,
          done: nodes ? (ok ?? 0) + (bad ?? 0) : null,
          ok: nodes ? ok : null,
          failed: nodes ? bad : null,
          job: live ? 'running' : e.state === 'accepted' || e.reject?.tier === 'T2' ? 'done' : null,
          attempt: 1,
          started_at: new Date(started).toISOString(),
          elapsed_ms: elapsed,
          est_ms: live ? est : null,
          eta_ms: live ? Math.max(0, est - (elapsed ?? 0)) : 0,
          parallel: 8,
          expected_slowest: (d.slowest ?? []).slice(0, 5),
          pipeline: d.woodpecker ?? null,
        }
      : null,
  }
}

// ----------------------------------------------------------------- router

const delay = (ms: number) => new Promise((r) => setTimeout(r, ms))
const notFound = (what: string) => new ApiError(404, { detail: { error: 'not_found', message: `${what} not found` } })

export async function fixtureFetch<T>(path: string, init: { method?: string; body?: unknown } = {}): Promise<T> {
  await delay(120)
  const url = new URL(path, 'http://fixture')
  const p = url.pathname
  const q = url.searchParams
  const method = (init.method ?? 'GET').toUpperCase()
  const out = async (): Promise<unknown> => {
    if (p === '/overview') return overview()
    if (p === '/me/mbs') return { admin: true, email: 'farce@exowatt.com', login: 'astherath' } satisfies MbsMe
    if (p === '/me/setup') return setupOf()
    if (p === '/skill') return SKILL
    if (p === '/keys' && method === 'GET') return keys
    if (p.startsWith('/keys/') && method === 'DELETE') {
      const k = keys.keys.find((x) => x.id === decodeURIComponent(p.slice(6)))
      if (!k) throw notFound('key')
      if (!k.can_revoke) throw new ApiError(403, { detail: { error: 'forbidden', message: 'GitHub signing keys are managed on GitHub' } })
      k.revoked_at = new Date().toISOString()
      k.can_revoke = false
      return undefined
    }
    if (p === '/repos' && method === 'GET') return REPOS
    if (p.startsWith('/repos/') && method === 'PUT') {
      const name = decodeURIComponent(p.slice(7))
      const b = init.body as Partial<MbsRepo>
      let r = REPOS.find((x) => x.repo === name)
      if (!r) {
        r = { repo: name, enabled: false, base_branch: 'main', artifact_deploy: false, has_template: false, stats: { submissions_30d: 0, accepted_30d: 0 } }
        REPOS.push(r)
      }
      Object.assign(r, b, { updated_by: 'farce@exowatt.com', updated_at: new Date().toISOString() })
      return r
    }
    if (p === '/submissions') {
      let list = EXP.map(summary).sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))
      if (q.get('repo')) list = list.filter((s) => s.repo === q.get('repo'))
      const signer = q.get('signer')
      if (signer) list = list.filter((s) => s.signer.toLowerCase() === signer.toLowerCase())
      const st = q.get('state')
      if (st) list = list.filter((s) => st.split(',').includes(s.state))
      const before = q.get('before')
      if (before) list = list.filter((s) => s.created_at < before)
      return list.slice(0, Number(q.get('limit') ?? 50))
    }
    const sub = p.match(/^\/submissions\/([^/]+)(\/nodes|\/progress|\/savings)?$/)
    if (sub) {
      const e = EXP.find((x) => x.id === decodeURIComponent(sub[1]))
      if (!e) throw notFound('submission')
      if (sub[2] === '/savings') return savingsOf(e)
      return sub[2] === '/nodes' ? nodesOf(e) : sub[2] === '/progress' ? progressOf(e) : detail(e)
    }
    if (p === '/log') {
      const size = B.leaves.length
      return { size, root: await rootAt(size), timestamp: B.leaves[size - 1].at } satisfies MbsLogHead
    }
    if (p === '/log/heads') {
      const heads: MbsLogHead[] = []
      for (const id of LEDGER_ORDER) {
        const size = sizeAfter(id)
        if (heads.some((h) => h.size === size)) continue
        heads.push({ size, root: await rootAt(size), timestamp: finished(EXP.find((e) => e.id === id)!) })
      }
      return heads.reverse()
    }
    if (p === '/log/leaves') {
      const start = Number(q.get('start') ?? 0)
      const limit = Math.min(1000, Number(q.get('limit') ?? 100))
      return B.leaves.slice(start, start + limit)
    }
    if (p === '/log/proof') {
      const wanted = (q.get('keys') ?? '').split(',').filter(Boolean)
      const size = Number(q.get('size') ?? B.leaves.length)
      // exact keys only, like the backend (CONTRACT-CHANGES C6); unknown ones come back in `missing`
      const found = wanted.map((k) => [k, B.leaves.findIndex((l) => l.key === k.toLowerCase())] as const)
      const idx = found.map(([, i]) => i).filter((i) => i >= 0 && i < size)
      const missing = found.filter(([, i]) => i < 0 || i >= size).map(([k]) => k)
      const h = (await hashes()).slice(0, size)
      const sorted = [...new Set(idx)].sort((a, b) => a - b)
      return {
        size,
        root: await rootAt(size),
        indices: sorted,
        leaves: sorted.map((i) => [B.leaves[i].key, B.leaves[i].out]),
        proof: sorted.length ? await multiproof(h, sorted) : [],
        missing,
      } satisfies MbsProof
    }
    const node = p.match(/^\/nodes\/([0-9a-fA-F]+)$/)
    if (node) {
      const k = node[1].toLowerCase()
      // the real box the explainer zooms into (its key is not in this synthetic ledger)
      if (FIXTURE_BOX.key.startsWith(k)) return FIXTURE_BOX
      const leaf = B.leaves.find((l) => l.key.startsWith(k))
      if (!leaf) throw notFound('node')
      const nm = B.names.get(leaf.key)!
      const subs = EXP.filter((e) => B.nodes.get(e.id)!.dag.some((d) => d.key === leaf.key))
      return {
        key: leaf.key,
        out: leaf.out,
        idx: leaf.i,
        kind: nm.kind,
        name: nm.name,
        repo: leaf.repo,
        appended_at: leaf.at,
        body: {
          kind: nm.kind,
          cmd: nm.kind === 'rustc' ? ['rustc', '--crate-name', nm.name.split(':')[1], '--edition=2021', '-C', nm.name.split(':')[2] ?? 'opt-level=0'] : [nm.name],
          toolchain: 'f3a0c51e9b27…',
          inputs: [{ type: 'git', path: 'backend/src/lib.rs' }, { type: 'crate', name: nm.name.split(':')[1] ?? nm.name }],
        },
        submissions: subs.map((e) => ({
          id: e.id,
          repo: e.repo,
          pr: e.pr,
          ref: e.ref,
          st: B.nodes.get(e.id)!.st.get(leaf.key)?.st ?? 'hit',
        })),
      } satisfies MbsLedgerNode
    }
    if (p === '/demo/verify' && method === 'POST') return demoVerify(((init.body as { tamper?: MbsScenario })?.tamper ?? 'none') as MbsScenario)
    if (p === '/try/token' && method === 'POST') return tryToken(init.body as { token_json?: string; sig?: string })
    throw notFound(p)
  }
  return (await out()) as T
}

/** Synchronous handles for tests. */
export const FIXTURE = {
  experiments: EXP,
  leaves: B.leaves,
  summary,
  detail,
  nodesOf,
  savingsOf,
  workOf,
  overview,
  repos: REPOS,
  skill: SKILL,
  keys,
}
