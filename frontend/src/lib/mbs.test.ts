import { describe, expect, it } from 'vitest'

import type { MbsSubmission } from '@/api/mbs'

import {
  bytes,
  codeHelp,
  count,
  detailNotes,
  groupNodes,
  liveStations,
  etaLabel,
  ms,
  promptPreview,
  replayPlan,
  stationsFor,
  STATIONS,
  tierSegments,
  tierStation,
} from './mbs'
import { FIXTURE, FIXTURE_SETUP_PROMPT, fixtureFetch } from './mbsFixtures'
import { kvLeaf, leafHash, mth, toHex, verifyLogProof, type LogProof } from './mbsMerkle'

// CONTRACT §19, verbatim: every reject/error code needs plain-language help in the reject panel.
const CODES_19 = `bad_token platform_unsupported repo_not_opted_in pr_not_opted_in sig_invalid sig_unknown_key sig_key_type
signer_mismatch head_mismatch base_mismatch tree_mismatch tree_too_large template_changed template_unknown_key
pipeline_root toolchain_not_allowed toolchain_drift outcome_failing dag_root key_payload output_payload
forbidden_flag inputs cycle checks_missing checks_differ plan release requires_missing unsupported_kind
tests_missing tests_mismatch
ledger_conflict blobs_missing blob_hash t2_mismatch t2_error dispatch_filtered client_outdated superseded`.split(/\s+/)

describe('pipeline stations', () => {
  it('maps tiers onto the 8-station rail', () => {
    expect(STATIONS).toHaveLength(8)
    expect(STATIONS.at(-1)?.id).toBe('deploy')
    expect(tierStation('T0a')).toBe(2)
    expect(tierStation('T0b')).toBe(2)
    expect(tierStation('T1')).toBe(3)
    expect(tierStation('T2')).toBe(4)
  })

  it('lights every station for an accepted release, skips artifact + deploy without one', () => {
    expect(stationsFor({ state: 'accepted', release: { sha256: 'x' } })).toEqual(Array(8).fill('ok'))
    const noRelease = stationsFor({ state: 'accepted', release: null })
    expect(noRelease.slice(0, 6)).toEqual(Array(6).fill('ok'))
    expect(noRelease.slice(6)).toEqual(['skip', 'skip'])
  })

  it('stops a rejection at the rejecting tier and skips everything after it', () => {
    const s = stationsFor({ state: 'rejected', reject: { tier: 'T2' } })
    expect(s.slice(0, 4)).toEqual(['ok', 'ok', 'ok', 'ok'])
    expect(s[4]).toBe('fail')
    expect(s.slice(5).every((x) => x === 'skip' || x === 'idle')).toBe(true)
    expect(replayPlan({ state: 'rejected', reject: { tier: 'T0a' } }).stop).toBe(2)
    expect(replayPlan({ state: 'accepted' }).stop).toBe(7)
  })

  it('shows in-flight submissions at the step that is working', () => {
    expect(liveStations('verifying').at).toBe(4)
    expect(liveStations('verifying').states[4]).toBe('active')
    expect(liveStations('needs_frontier').at).toBe(3)
  })
})

describe('formatting', () => {
  it('formats counts, bytes and durations', () => {
    expect(count(1177)).toBe('1,177')
    expect(count(null)).toBe('—')
    expect(bytes(929)).toBe('929 B')
    expect(ms(8.7)).toBe('8.7 ms')
    expect(ms(638)).toBe('638 ms')
    expect(ms(56_830)).toBe('57 s')
    expect(ms(351_200)).toBe('5m 51s')
    expect(ms(239_713)).toBe('4m') // never "3m 60s"
    expect(ms(59_600)).toBe('1m')
    expect(etaLabel(1_055_000, 795_000)).toBe('≈ 4m 20s left')
    expect(etaLabel(1_055_000, 1_235_000)).toBe('3m over estimate')
    expect(etaLabel(1_055_000, 1_055_400)).toBe('about done')
    expect(etaLabel(null, 5)).toBeNull()
  })

  it('previews the first lines of the setup prompt', () => {
    expect(promptPreview(FIXTURE_SETUP_PROMPT, 2).split('\n')).toHaveLength(2)
  })

  it('explains every §19 reject code', () => {
    expect(CODES_19).toHaveLength(40)
    expect(CODES_19.filter((c) => !codeHelp(c))).toEqual([])
  })

  it('lays tiers out in order and drops the ones that did not run', () => {
    const seg = tierSegments({ t0a_ms: 400, t1_ms: 8.7, t0b_ms: 638, t2_wall_ms: 55_720 })
    expect(seg.map((s) => s.key)).toEqual(['t0a', 't1', 't0b', 't2'])
  })
})

describe('fixtures', () => {
  it('has the measured 1 177-node DAG grouped by kind, mismatches first', () => {
    const b = FIXTURE.experiments.find((e) => e.id.endsWith('0b'))!
    const nodes = FIXTURE.nodesOf(b)
    expect(nodes.nodes).toHaveLength(1177)
    const groups = groupNodes(nodes.nodes, nodes.kinds)
    expect(groups[0].kind).toBe('rustc')
    expect(groups.reduce((a, g) => a + g.nodes.length, 0)).toBe(1177)
    expect(nodes.nodes.filter((n) => n.st !== 'hit')).toHaveLength(10)
  })

  it('builds a real RFC 6962 ledger of 1 239 leaves whose root matches the signed head', async () => {
    expect(FIXTURE.leaves).toHaveLength(1239)
    const log = await fixtureFetch<{ size: number; root: string }>('/log')
    expect(log.size).toBe(1239)
    const hashes = await Promise.all(FIXTURE.leaves.map(async (l) => leafHash(await kvLeaf(l.key, l.out))))
    expect(toHex(await mth(hashes))).toBe(log.root)
  })

  it('serves inclusion proofs that verify in the browser, and fail when tampered', async () => {
    const keys = FIXTURE.leaves.slice(1177, 1188).map((l) => l.key)
    const proof = await fixtureFetch<LogProof>(`/log/proof?keys=${keys.join(',')}&size=1188`)
    const head = (await fixtureFetch<{ size: number; root: string }[]>('/log/heads?limit=50')).find((h) => h.size === 1188)!
    const ok = await verifyLogProof(proof, { size: 1188, root: head.root, keys })
    expect(ok.ok).toBe(true)
    expect(ok.count).toBe(11)
    const bad = structuredClone(proof)
    bad.leaves[0][1] = bad.leaves[0][1].replace(/^./, (c) => (c === '0' ? '1' : '0'))
    expect((await verifyLogProof(bad, { size: 1188, root: head.root, keys })).ok).toBe(false)
  })

  it('writes per-submission rail captions', async () => {
    const b = FIXTURE.experiments.find((e) => e.id.endsWith('0b'))!
    const v = (await FIXTURE.detail(b)) as MbsSubmission
    const notes = detailNotes(v)
    expect(notes[0]).toBe('1,177 nodes recorded')
    expect(notes[4]).toMatch(/^10 re-run in /)
    const f1 = FIXTURE.experiments.find((e) => e.id.endsWith('f1'))!
    expect(detailNotes((await FIXTURE.detail(f1)) as MbsSubmission)[4]).toBe('stopped: t2_mismatch')
  })
})
