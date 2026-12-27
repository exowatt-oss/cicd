import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { describe, expect, it } from 'vitest'

import type { LmnopFinding, LmnopPr } from '@/api/lmnop'

import {
  BACKRONYMS,
  blockedLabel,
  cadence,
  ciTime,
  countdown,
  countdownShort,
  dayHeading,
  describeSchedule,
  groupPrsByDay,
  latestSlot,
  modelName,
  nextSlot,
  pickBackronym,
  pillState,
  runStatus,
  scheduleLabel,
  slotHours,
  splitInitial,
  toTargets,
  unroll,
  utcLabel,
} from './lmnop'

const read = (rel: string) => readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf8')

describe('backronyms', () => {
  it('bundles the backend list verbatim', () => {
    // The frontend copy must never drift from the canonical list the API serves.
    const backend = read('../../../backend/src/app/lmnop/backronyms.json')
    const frontend = read('./lmnopBackronyms.json')
    expect(frontend).toBe(backend)
  })

  it('is 40 recursive LMNOP expansions', () => {
    expect(BACKRONYMS).toHaveLength(40)
    for (const b of BACKRONYMS) {
      expect(b.words).toHaveLength(5)
      expect(b.words[0]).toBe('LMNOP')
      expect(b.words.slice(1).map((w) => w[0]).join('')).toBe('MNOP')
      expect([...b.words, b.tail].filter(Boolean).join(' ')).toBe(b.text)
    }
    expect(new Set(BACKRONYMS.map((b) => b.text)).size).toBe(40)
  })

  it('never picks the one shown last', () => {
    const n = BACKRONYMS.length
    for (let not = 0; not < n; not++) {
      for (const r of [0, 0.01, 0.5, 0.97, 0.999999]) {
        const i = pickBackronym(n, not, () => r)
        expect(i).not.toBe(not)
        expect(i).toBeGreaterThanOrEqual(0)
        expect(i).toBeLessThan(n)
      }
    }
  })

  it('reaches every other entry and ignores a bogus last index', () => {
    const n = 5
    const seen = new Set<number>()
    for (let k = 0; k < 4; k++) seen.add(pickBackronym(n, 2, () => k / 4))
    expect([...seen].sort()).toEqual([0, 1, 3, 4])
    expect(pickBackronym(n, 99, () => 0.999)).toBe(4)
    expect(pickBackronym(n, null, () => 0)).toBe(0)
    expect(pickBackronym(1, 0)).toBe(0)
  })

  it('splits initials and unrolls the recursion', () => {
    expect(splitInitial('Mops up')).toEqual(['M', 'ops up'])
    const b = { words: ['LMNOP', 'Mends', 'Nightly', 'Obstinate', 'Pipelines'], tail: '', text: '' }
    expect(unroll(b, 0)).toBe('LMNOP Mends Nightly Obstinate Pipelines')
    expect(unroll(b, 2)).toBe(
      '((LMNOP Mends Nightly Obstinate Pipelines) Mends Nightly Obstinate Pipelines) Mends Nightly Obstinate Pipelines',
    )
    const tailed = { words: ['LMNOP', 'Mostly', 'Notices', 'Other', "People's"], tail: 'flakes', text: '' }
    expect(unroll(tailed, 1)).toBe("(LMNOP Mostly Notices Other People's flakes) Mostly Notices Other People's flakes")
  })
})

const metrics = {
  runs: 10,
  fail_rate: 0.2,
  flake_count: 1,
  p50_duration_s: 60,
  p95_duration_s: 120,
  queue_wait_p95_s: null,
  ci_minutes: 30,
  worst_step: null,
}

function finding(p: Partial<LmnopFinding>): LmnopFinding {
  return {
    repo: 'Exowatt-Labs/a',
    kind: 'failing',
    score: 50,
    headline: 'h',
    metrics,
    sample_pipelines: [],
    eligible_today: true,
    blocked_reason: null,
    ...p,
  }
}

describe('toTargets', () => {
  it('groups by repo, best finding first, eligible repos first', () => {
    const t = toTargets([
      finding({ repo: 'o/blocked', score: 99, eligible_today: false, blocked_reason: 'pr_opened_today' }),
      finding({ repo: 'o/a', kind: 'flaky', score: 40, metrics: { ...metrics, queue_wait_p95_s: 30 } }),
      finding({ repo: 'o/a', kind: 'failing', score: 70 }),
      finding({ repo: 'o/b', kind: 'slow', score: 60 }),
    ])
    expect(t.map((x) => x.repo)).toEqual(['o/a', 'o/b', 'o/blocked'])
    expect(t[0].findings.map((f) => f.kind)).toEqual(['failing', 'flaky'])
    expect(t[0].score).toBe(70)
    // a metric only the second finding carries still shows
    expect(t[0].metrics.queue_wait_p95_s).toBe(30)
    expect(t[2].eligible).toBe(false)
    expect(t[2].blocked).toBe('pr_opened_today')
  })

  it('keeps a review-cooldown reason on a blocked repo', () => {
    const t = toTargets([
      finding({ repo: 'o/cool', score: 90, eligible_today: false, blocked_reason: 'reviewed_recently' }),
      finding({ repo: 'o/stuck', score: 80, eligible_today: false, blocked_reason: 'closed_stuck_recently' }),
      finding({ repo: 'o/ok', score: 10 }),
    ])
    expect(t.map((x) => [x.repo, x.eligible, x.blocked])).toEqual([
      ['o/ok', true, null],
      ['o/cool', false, 'reviewed_recently'],
      ['o/stuck', false, 'closed_stuck_recently'],
    ])
  })

  it('labels why a repo is not eligible', () => {
    expect(blockedLabel('pr_opened_today')).toBe('PR opened today')
    expect(blockedLabel('open_pr_exists')).toBe('Open PR exists')
    expect(blockedLabel('reviewed_recently')).toBe('Reviewed recently')
    expect(blockedLabel('closed_stuck_recently')).toBe('Closed as stuck recently')
    expect(blockedLabel(null)).toBe('Not eligible')
    expect(blockedLabel(undefined)).toBe('Not eligible')
    // a reason this build does not know yet renders generically instead of crashing
    expect(blockedLabel('some_new_reason')).toBe('Some new reason')
  })
})

describe('PR ledger', () => {
  const pr = (repo: string, day: string, at: string): LmnopPr => ({
    repo,
    number: 1,
    url: null,
    title: 't',
    opened_at: at,
    day,
    state: 'open',
    kinds: ['flaky'],
    run_id: 1,
    ci_state: null,
  })

  it('groups by UTC day, newest first', () => {
    const g = groupPrsByDay([
      pr('o/a', '2026-10-24', '2026-10-24T09:10:00Z'),
      pr('o/b', '2026-10-25', '2026-10-25T09:05:00Z'),
      pr('o/c', '2026-10-25', '2026-10-25T09:20:00Z'),
    ])
    expect(g.map((d) => d.day)).toEqual(['2026-10-25', '2026-10-24'])
    expect(g[0].prs.map((p) => p.repo)).toEqual(['o/c', 'o/b'])
  })

  it('names days relative to the UTC today', () => {
    const now = Date.parse('2026-10-25T23:40:00Z')
    expect(dayHeading('2026-10-25', now)).toBe('Today')
    expect(dayHeading('2026-10-24', now)).toBe('Yesterday')
    expect(dayHeading('2026-10-20', now)).toBe('Tue, Oct 20')
    expect(dayHeading('2025-12-31', now)).toBe('Wed, Dec 31, 2025')
  })
})

describe('formatting', () => {
  const now = Date.parse('2026-10-25T23:40:00Z')
  it('counts down to the next run', () => {
    expect(countdown('2026-10-26T09:00:00Z', now)).toBe('9h 20m 00s')
    expect(countdown('2026-10-25T23:44:05Z', now)).toBe('4m 05s')
    expect(countdown('2026-10-25T23:40:42Z', now)).toBe('42s')
    expect(countdown('2026-10-28T09:00:00Z', now)).toBe('2d 9h 20m')
    expect(countdown('2026-10-25T23:00:00Z', now)).toBe('due now')
    expect(countdown(null, now)).toBe('—')
    expect(countdownShort('2026-10-26T09:00:00Z', now)).toBe('9h 20m')
    expect(countdownShort('2026-10-26T00:40:00Z', now)).toBe('1h')
    expect(countdownShort('2026-10-25T23:52:30Z', now)).toBe('12m')
    expect(countdownShort('2026-10-25T23:40:30Z', now)).toBe('under a minute')
    expect(countdownShort('2026-10-28T09:00:00Z', now)).toBe('2d 9h')
  })

  it('reads the schedule', () => {
    expect(scheduleLabel('0 9 * * *')).toBe('Daily at 09:00 UTC')
    expect(scheduleLabel('30 14 * * *')).toBe('Daily at 14:30 UTC')
    expect(scheduleLabel('0 9 * * 1-5')).toBe('cron 0 9 * * 1-5 (UTC)')
    // the backend's cron form of every schedule mode
    expect(scheduleLabel('0 */6 * * *')).toBe('Every 6 hours')
    expect(scheduleLabel('0 * * * *')).toBe('Every hour')
    expect(scheduleLabel('0 9 * * 1')).toBe('Weekly on Mon at 09:00 UTC')
    expect(scheduleLabel('0 21 * * 0')).toBe('Weekly on Sun at 21:00 UTC')
    expect(scheduleLabel('')).toBe('Paused')
  })

  it('formats CI minutes, models and run states', () => {
    expect(ciTime(812)).toBe('13h 32m')
    expect(ciTime(45)).toBe('45m')
    expect(ciTime(120)).toBe('2h')
    expect(ciTime(null)).toBe('—')
    expect(modelName('claude-opus')).toBe('Claude Opus')
    expect(modelName('anthropic/claude-opus-5-5')).toBe('Claude Opus 5.5')
    expect(runStatus('partial')).toEqual({ tone: 'warn', label: 'Partial' })
    expect(runStatus('succeeded').tone).toBe('ok')
    expect(runStatus('weird').label).toBe('Weird')
  })
})

describe('run schedule', () => {
  const ms = (iso: string) => Date.parse(iso)
  const MON_1430 = ms('2026-10-26T14:30:00Z') // a Monday
  const every = (n: number) => ({ mode: 'every_n_hours' as const, every_hours: n, hour_utc: 9, weekday: 0 })
  const daily = (h: number) => ({ mode: 'daily' as const, every_hours: 6, hour_utc: h, weekday: 0 })
  const weekly = (wd: number, h: number) => ({ mode: 'weekly' as const, every_hours: 6, hour_utc: h, weekday: wd })
  const paused = { mode: 'paused' as const, every_hours: 6, hour_utc: 9, weekday: 0 }

  it('describes every mode like the backend', () => {
    expect(describeSchedule(paused)).toBe('Paused')
    expect(describeSchedule(every(1))).toBe('Every hour')
    expect(describeSchedule(every(6))).toBe('Every 6 hours')
    expect(describeSchedule(daily(9))).toBe('Daily at 09:00 UTC')
    expect(describeSchedule(weekly(4, 16))).toBe('Weekly on Fri at 16:00 UTC')
  })

  it('computes slots in UTC (the same table as the backend tests)', () => {
    const cases: [Parameters<typeof latestSlot>[0], number, string, string][] = [
      [every(1), MON_1430, '2026-10-26T14:00:00Z', '2026-10-26T15:00:00Z'],
      [every(6), MON_1430, '2026-10-26T12:00:00Z', '2026-10-26T18:00:00Z'],
      [every(8), MON_1430, '2026-10-26T08:00:00Z', '2026-10-26T16:00:00Z'],
      [every(12), ms('2026-10-26T23:59:00Z'), '2026-10-26T12:00:00Z', '2026-10-27T00:00:00Z'],
      [daily(9), MON_1430, '2026-10-26T09:00:00Z', '2026-10-27T09:00:00Z'],
      [daily(9), ms('2026-10-26T08:59:00Z'), '2026-10-25T09:00:00Z', '2026-10-26T09:00:00Z'],
      [weekly(0, 9), MON_1430, '2026-10-26T09:00:00Z', '2026-11-02T09:00:00Z'],
      [weekly(0, 15), MON_1430, '2026-10-19T15:00:00Z', '2026-10-26T15:00:00Z'],
      [weekly(4, 9), MON_1430, '2026-10-23T09:00:00Z', '2026-10-30T09:00:00Z'],
      [weekly(6, 23), MON_1430, '2026-10-25T23:00:00Z', '2026-11-01T23:00:00Z'],
    ]
    for (const [s, now, latest, next] of cases) {
      expect(latestSlot(s, now), JSON.stringify(s)).toBe(ms(latest))
      expect(nextSlot(s, now), JSON.stringify(s)).toBe(ms(next))
    }
    expect(latestSlot(paused, MON_1430)).toBeNull()
    expect(nextSlot(paused, MON_1430)).toBeNull()
  })

  it('lists every-N slots and labels instants in UTC', () => {
    expect(slotHours(6)).toBe('00:00 · 06:00 · 12:00 · 18:00')
    expect(slotHours(1)).toBe('00:00, 01:00 … 23:00')
    expect(utcLabel('2026-10-27T09:00:00Z', MON_1430)).toBe('Tue 09:00 UTC')
    expect(utcLabel('2026-11-02T09:00:00Z', MON_1430)).toBe('Nov 2, 09:00 UTC')
  })

  it('opens the one-liner with the cadence', () => {
    const base = { schedule: '0 9 * * *' }
    expect(cadence(undefined)).toBe('Every day at 09:00 UTC')
    expect(cadence(base)).toBe('Every day at 09:00 UTC')
    expect(cadence({ ...base, schedule_description: 'Every 6 hours', schedule_mode: 'every_n_hours' })).toBe('Every 6 hours')
    expect(cadence({ ...base, schedule_description: 'Weekly on Mon at 09:00 UTC', schedule_mode: 'weekly' })).toBe(
      'Every Monday at 09:00 UTC',
    )
    expect(cadence({ schedule: '', schedule_description: 'Paused', schedule_mode: 'paused' })).toBe(
      'When someone starts a run,',
    )
  })

  it('says what the header pill shows, old backends included', () => {
    const s = { enabled: true, schedule: '0 9 * * *' } as Parameters<typeof pillState>[0]
    expect(pillState(s)).toEqual({ label: 'Daily at 09:00 UTC', tone: 'ok', requested: false })
    expect(pillState({ ...s, enabled: false })).toEqual({ label: 'Paused', tone: 'warn', requested: false })
    expect(pillState({ ...s, schedule_description: 'Every 4 hours', run_requested_at: '2026-10-26T14:00:00Z' })).toEqual({
      label: 'Every 4 hours',
      tone: 'ok',
      requested: true,
    })
    expect(pillState({ ...s, enabled: false, schedule: '', schedule_description: 'Paused' }).tone).toBe('warn')
    expect(pillState({ ...s, switched_off: true }).label).toBe('Switched off')
  })
})
