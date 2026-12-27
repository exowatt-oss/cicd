import { describe, expect, it } from 'vitest'

import {
  cachePct,
  capPct,
  compact,
  coverage,
  engineDetail,
  engineShort,
  FALLBACK_NOTE,
  findingParts,
  guardInfo,
  hasRouting,
  isPlaceholderOrg,
  kindLabel,
  laneSplit,
  latency,
  modelLabel,
  modelShort,
  ms,
  plural,
  pollerHealth,
  pollerInfo,
  repoName,
  routerState,
  routeView,
  savingPct,
  skipLabel,
  usd,
  usdFine,
  versionLabel,
} from './prReviewer'

describe('modelLabel', () => {
  it('names gateway aliases and GPT ids, with the effort', () => {
    expect(modelLabel('sol', 'xhigh')).toBe('GPT-6.1 Sol · xhigh')
    expect(modelLabel('openai/sol')).toBe('GPT-6.1 Sol')
    expect(modelLabel('gpt-6.1-sol', 'high')).toBe('GPT-6.1 Sol · high')
    expect(modelLabel('claude-x')).toBe('claude-x')
    expect(modelLabel(null)).toBe('—')
    expect(modelLabel('terra')).toBe('GPT-6.1 Terra')
    expect(modelLabel('exowatt/luna')).toBe('GPT-5.6 Luna')
    expect(modelLabel('Wingman v2 (A57)')).toBe('Wingman v2 (A57)')
  })
})

describe('modelShort / cachePct', () => {
  it('shortens lanes and computes the cached share', () => {
    expect(['sol', 'luna', 'terra'].map(modelShort)).toEqual(['Sol', 'Luna', 'Terra'])
    expect(cachePct(42, 100)).toBe(42)
    expect(cachePct(1, 3)).toBe(33.3)
    expect(cachePct(5, 0)).toBeNull()
    expect(cachePct(null, 10)).toBeNull()
  })
})

describe('engineDetail', () => {
  const v2 = {
    name: 'v2_a57',
    label: 'Wingman v2 (A57)',
    router: 'Graft v2 L14 CPU',
    router_status: 'active',
    models: ['sol', 'luna', 'terra'],
    kv_stagger_s: 1.5,
  }
  it('describes the router, lanes and stagger', () => {
    expect(engineDetail(v2)).toEqual({ detail: 'Graft v2 L14 router · Sol / Luna / Terra · 1.5s KV stagger', note: null })
  })
  it('notes the Sol-lane fallback calmly', () => {
    expect(engineDetail({ ...v2, router_status: 'fallback_sol_lanes' }).note).toBe(
      "Graft ONNX trunk isn't hydrated on this host, so chunks run on the safe Sol lanes.",
    )
    expect(FALLBACK_NOTE).not.toMatch(/not on host|yet/)
  })
  it('adds the Graft load time when the reviewer reports it', () => {
    expect(engineDetail({ ...v2, graft_load_ms: 412.7 }).detail).toBe(
      'Graft v2 L14 router · Sol / Luna / Terra · 1.5s KV stagger · 413\u00a0ms load',
    )
  })
  it('is quiet for legacy and missing engines', () => {
    expect(engineDetail(null)).toEqual({ detail: null, note: null })
    const legacy = { name: 'sol_prod', label: 'GPT-6.1 Sol', router: null, router_status: 'disabled', models: ['sol'], kv_stagger_s: null }
    expect(engineDetail(legacy)).toEqual({ detail: null, note: null })
  })
})

describe('usd', () => {
  it('uses as many decimals as the size needs', () => {
    expect(usd(0)).toBe('$0')
    expect(usd(0.004)).toBe('<$0.01')
    expect(usd(0.08)).toBe('$0.08')
    expect(usd(4.2)).toBe('$4.20')
    expect(usd(128.4)).toBe('$128')
    expect(usd(1284)).toBe('$1,284')
    expect(usd(12_340)).toBe('$12.3k')
    expect(usd(-3.5)).toBe('−$3.50')
    expect(usd(null)).toBe('—')
    expect(usd(Number.NaN)).toBe('—')
  })
})

describe('compact', () => {
  it('abbreviates token counts', () => {
    expect(compact(1284)).toBe('1,284')
    expect(compact(860_000)).toBe('860k')
    expect(compact(14_637_104)).toBe('14.6M')
    expect(compact(2_000_000)).toBe('2M')
    expect(compact(undefined)).toBe('—')
  })
})

describe('labels', () => {
  it('words skip reasons, kinds and plurals', () => {
    expect(skipLabel('merged_during_wait')).toBe('Merged during wait')
    expect(skipLabel('lockfile_only')).toBe('Lockfiles only')
    expect(skipLabel('brand_new-reason')).toBe('Brand new reason')
    expect(skipLabel(null)).toBe('Skipped')
    expect(kindLabel('on_demand')).toBe('On demand')
    expect(kindLabel('incremental')).toBe('Incremental')
    expect(kindLabel(undefined)).toBe('—')
    expect(plural(1, 'review')).toBe('1 review')
    expect(plural(1284, 'review')).toBe('1,284 reviews')
    expect(repoName('exowatt-oss/cicd')).toBe('cicd')
    expect(versionLabel('1e9646e4d7bf3ff37e1aab4301fc9e2c17aad751')).toBe('1e9646e')
    expect(versionLabel('0.9.3')).toBe('0.9.3')
  })
})

describe('guardInfo', () => {
  it('maps the budget guard onto a tone', () => {
    expect(guardInfo('ok')).toEqual({ tone: 'ok', label: 'Accepting reviews' })
    expect(guardInfo(null).tone).toBe('ok')
    expect(guardInfo('paused_full')).toEqual({ tone: 'warn', label: 'Full reviews paused' })
    expect(guardInfo('paused_all')).toEqual({ tone: 'fail', label: 'All reviews paused' })
    expect(guardInfo('throttled').tone).toBe('warn')
  })
})

describe('pollerInfo', () => {
  const now = Date.parse('2026-10-07T20:30:00Z')
  it('reads the poller state', () => {
    expect(pollerInfo('running', '2026-10-07T20:29:30Z', now)).toEqual({ tone: 'ok', label: 'Polling', stale: false })
    expect(pollerInfo('error', null, now).tone).toBe('fail')
    expect(pollerInfo('stopped', null, now).label).toBe('Stopped')
    expect(pollerInfo(undefined, null, now)).toEqual({ tone: 'idle', label: 'Unknown', stale: false })
  })
  it('calls a healthy state without a recent poll "Not polling"', () => {
    expect(pollerInfo('running', '2026-10-07T20:20:00Z', now)).toEqual({ tone: 'warn', label: 'Not polling', stale: true })
  })
})

describe('findingParts', () => {
  it('keeps non-zero counts, most severe first', () => {
    expect(findingParts({ critical: 0, major: 2, minor: 0, suggestions: 1 }).map((p) => [p.n, p.label, p.tone])).toEqual([
      [2, 'major', 'warn'],
      [1, 'suggestion', 'muted'],
    ])
    expect(findingParts({ critical: 1, major: 0, minor: 3, suggestions: 4 }).map((p) => p.label)).toEqual([
      'critical',
      'minor',
      'suggestions',
    ])
    expect(findingParts(null)).toEqual([])
  })
})

describe('routerState', () => {
  const v2 = { name: 'v2_a57', router: 'Graft v2 L14 CPU', router_status: 'active', models: ['sol'] }
  it('words the router state without alarm', () => {
    expect(routerState(v2)).toEqual({ kind: 'active', label: 'Graft v2 L14 · active' })
    expect(routerState({ ...v2, router_status: 'fallback_sol_lanes' })).toEqual({ kind: 'fallback', label: 'Graft fallback · Sol lanes' })
    expect(routerState({ ...v2, router_status: 'disabled' })).toEqual({ kind: 'off', label: 'Graft off · Sol lanes' })
    expect(routerState({ ...v2, router_status: null })).toEqual({ kind: 'unknown', label: 'Graft v2 L14' })
    expect(routerState({ name: 'sol_prod', router: null, router_status: 'disabled', models: ['sol'] }).kind).toBe('none')
    expect(routerState(null).kind).toBe('none')
  })
  it('names the engine for the headline', () => {
    expect(engineShort(v2, 'Wingman v2 (A57)')).toBe('Wingman v2')
    expect(engineShort({ name: 'sol_prod', label: 'GPT-6.1 Sol', models: [] }, 'sol')).toBe('GPT-6.1 Sol')
    expect(engineShort(null, 'sol')).toBe('GPT-6.1 Sol')
    expect(engineShort(null, null)).toBe('Reviewer')
  })
})

describe('coverage / isPlaceholderOrg', () => {
  const orgs = [
    { org: 'Exowatt-Labs', installation_id: 1, repos_covered: 96 },
    { org: 'Exowatt-EMS', installation_id: 2, repos_covered: 23 },
    { org: 'Exowatt-ExoDyne', installation_id: null, repos_covered: null },
    { org: 'Exowatt-New', installation_id: 4, repos_covered: null },
  ]
  it('leaves placeholder orgs out of the coverage', () => {
    expect(orgs.map(isPlaceholderOrg)).toEqual([false, false, true, false])
    const c = coverage(orgs)
    expect(c.orgs.map((o) => o.org)).toEqual(['Exowatt-Labs', 'Exowatt-EMS', 'Exowatt-New'])
    expect(c.repos).toBe(119)
    expect(coverage([orgs[3]]).repos).toBeNull()
    expect(coverage([])).toEqual({ orgs: [], repos: null })
  })
})

describe('pollerHealth', () => {
  const poll = '2026-12-09T16:40:00Z'
  const base = { state: 'running', running: [], queued: [], last_poll_at: poll }
  it('fails only while the latest error is not older than the latest poll', () => {
    expect(pollerHealth({ ...base, last_error: 'GitHub 502', last_error_at: '2026-12-09T16:12:00Z' })).toEqual({
      failing: false,
      recovered: true,
      error: 'GitHub 502',
      at: '2026-12-09T16:12:00Z',
    })
    expect(pollerHealth({ ...base, last_error: 'GitHub 502', last_error_at: poll }).failing).toBe(true)
    expect(pollerHealth({ ...base, last_error: 'GitHub 502', last_error_at: '2026-12-09T16:41:00Z' }).failing).toBe(true)
    expect(pollerHealth({ ...base, last_poll_at: null }).failing).toBe(true)
    expect(pollerHealth(base)).toEqual({ failing: false, recovered: false, error: null, at: null })
    expect(pollerHealth(null).failing).toBe(false)
    // an error without a time cannot be aged: shown, but not as a live failure
    expect(pollerHealth({ ...base, last_error: 'boom' })).toMatchObject({ failing: false, error: 'boom' })
  })
})

describe('routeView', () => {
  it('shows Graft numbers only for a Graft-routed review', () => {
    const v = routeView({
      engine: 'v2_a57',
      route: { tier: 'T2', source: 'graft_v2', p_chunk: 0.81, hunks: 6, cpu_ms: 24.2, workers: 3, models: ['sol', 'luna'] },
    })
    expect(v).toMatchObject({ kind: 'graft', cpuMs: 24.2, p: 0.81, workers: 3, models: ['sol', 'luna'] })
    expect(v.kind === 'graft' && v.lane.name).toBe('Parallel Squad')
  })
  it('calls every fallback "Sol lanes" with its reason', () => {
    for (const [source, reason] of [
      ['fallback_no_hunks', 'no scorable hunks'],
      ['fallback_unavailable', 'router unavailable'],
      ['fallback_error', 'router error'],
      ['fallback_new_thing', 'fallback new thing'],
    ]) {
      expect(routeView({ route: { tier: 'T1', source, models: ['sol'] } })).toMatchObject({ kind: 'fallback', reason })
    }
  })
  it('names the engine when there is no route, and nothing when there is neither', () => {
    expect(routeView({ engine: 'sol_prod', route: null })).toMatchObject({ kind: 'engine', label: 'Sol-high (v1)' })
    expect(routeView({ engine: 'v2_a57', route: null })).toMatchObject({ kind: 'engine', label: 'Wingman v2' })
    expect(routeView({})).toEqual({ kind: 'none' })
  })
})

describe('laneSplit / hasRouting', () => {
  it('splits classified reviews across the lanes', () => {
    const r = { classified_reviews: 42, graft_classified: 35, fallback_reviews: 7, tiers: { T0: 11, T1: 8, T2: 23 }, total_hunks: 318 }
    expect(hasRouting(r)).toBe(true)
    expect(laneSplit(r).map((x) => [x.lane.tier, x.n, x.pct])).toEqual([
      ['T0', 11, 26],
      ['T1', 8, 19],
      ['T2', 23, 55],
    ])
    expect(hasRouting({ ...r, classified_reviews: 0 })).toBe(false)
    expect(hasRouting(null)).toBe(false)
    expect(laneSplit(null).map((x) => x.pct)).toEqual([null, null, null])
  })
})

describe('number formats', () => {
  it('formats router ms, fine costs, latency and the Copilot saving', () => {
    const nb = (x: string) => x.replace(' ', '\u00a0') // the unit never wraps away from its number
    expect([ms(4.24), ms(24.8), ms(412.7), ms(1520), ms(null), ms(-1)]).toEqual([nb('4.2 ms'), nb('25 ms'), nb('413 ms'), nb('1.5 s'), '—', '—'])
    expect([capPct(0.27), capPct(0.0046), capPct(0), capPct(null)]).toEqual(['27%', '<1%', '0%', null])
    expect([usdFine(0.0242), usdFine(0.0004), usdFine(0), usdFine(1.5), usdFine(null)]).toEqual([
      '$0.024',
      '<$0.001',
      '$0',
      '$1.50',
      '—',
    ])
    expect([latency(11.43), latency(123), latency(null)]).toEqual(['11.4s', '2m 3s', '—'])
    expect(savingPct({ saving_usd: 46.2, copilot_estimate_usd: 50.4, p50_sample: 0, p50_complete: true })).toBe(92)
    expect(savingPct({ saving_usd: -5, copilot_estimate_usd: 10, p50_sample: 0, p50_complete: true })).toBe(-50)
    expect(savingPct({ saving_usd: null, p50_sample: 0, p50_complete: true })).toBeNull()
  })
})

