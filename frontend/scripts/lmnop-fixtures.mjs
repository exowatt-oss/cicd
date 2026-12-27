#!/usr/bin/env node
/**
 * Dev-only fixture API for designing the LMNOP page without the backend.
 * Not imported by src/, so it never reaches a production build.
 *
 *   node scripts/lmnop-fixtures.mjs            # :8787, scenario "populated"
 *   API_PROXY_TARGET=http://localhost:8787 npm run dev
 *   curl 'localhost:8787/__scenario?name=empty'   # populated | empty | quiet | missing | error | loading
 *   curl 'localhost:8787/__scenario?role=reader&running=1&off=0&reset=1'   # run schedule knobs (below)
 *
 * populated: everything filled.        empty: never run, GitHub App not connected, targets live.
 * quiet: never run, no targets.        missing: every /api/lmnop route 404s (backend not deployed).
 * error: every /api/lmnop route 500s.  loading: /api/lmnop answers after 10 minutes.
 * The app shell's own routes (/api/auth/me, /api/status, /api/outage) get small stubs.
 *
 * Run schedule (GET/PUT /api/lmnop/schedule, POST/DELETE /api/lmnop/run-now) keeps an
 * in-memory schedule, like the backend: role=admin|reader (can_edit; a reader gets 403 on
 * writes), running=1 (a run in progress: Run now → 409), off=1 (LMNOP_ENABLED=false),
 * reset=1 (back to the default, daily at 09:00 UTC).
 */
import http from 'node:http'

const PORT = Number(process.env.PORT ?? 8787)
let scenario = process.env.LMNOP_SCENARIO ?? 'populated'

const H = 3_600_000
const D = 24 * H
const iso = (t) => new Date(t).toISOString().replace(/\.\d{3}Z$/, 'Z')
const dayOf = (t) => new Date(t).toISOString().slice(0, 10)

function clock() {
  const now = Date.now()
  const today9 = Date.UTC(new Date(now).getUTCFullYear(), new Date(now).getUTCMonth(), new Date(now).getUTCDate(), 9)
  const lastRun = now >= today9 ? today9 : today9 - D
  return { now, lastRun, next: lastRun + D }
}

// ----------------------------------------------------------------- run schedule (mirrors app/lmnop/schedule.py)

const TICK_MIN = 15
const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
const hh = (h) => `${String(h).padStart(2, '0')}:00`
const knobs = { role: 'admin', running: false, off: false }
const DEFAULT_SCHED = () => ({
  mode: 'daily', every_hours: 6, hour_utc: 9, weekday: 0,
  updated_by: 'default', updated_at: iso(Date.now() - 3 * D), run_requested_at: null, run_requested_by: null,
})
let sched = DEFAULT_SCHED()
const history = []

function describe(x) {
  if (x.mode === 'paused') return 'Paused'
  if (x.mode === 'every_n_hours') return x.every_hours === 1 ? 'Every hour' : `Every ${x.every_hours} hours`
  if (x.mode === 'daily') return `Daily at ${hh(x.hour_utc)} UTC`
  return `Weekly on ${WEEKDAYS[x.weekday]} at ${hh(x.hour_utc)} UTC`
}
function cron(x) {
  if (x.mode === 'every_n_hours') return x.every_hours === 1 ? '0 * * * *' : `0 */${x.every_hours} * * *`
  if (x.mode === 'daily') return `0 ${x.hour_utc} * * *`
  if (x.mode === 'weekly') return `0 ${x.hour_utc} * * ${(x.weekday + 1) % 7}`
  return ''
}
function nextSlot(x, now) {
  const d = new Date(now)
  const day0 = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate())
  if (x.mode === 'every_n_hours') return day0 + (Math.floor(d.getUTCHours() / x.every_hours) + 1) * x.every_hours * H
  if (x.mode === 'daily') {
    const c = day0 + x.hour_utc * H
    return c > now ? c : c + D
  }
  if (x.mode === 'weekly') {
    const c = day0 - (((d.getUTCDay() + 6) % 7) - x.weekday) * D + x.hour_utc * H
    return c > now ? c : c + 7 * D
  }
  return null
}
const nextTick = (now) => Math.floor(now / (TICK_MIN * 60_000) + 1) * TICK_MIN * 60_000

function nextRun(now) {
  if (knobs.off) return null
  if (sched.run_requested_at && !knobs.running) return nextTick(now)
  return nextSlot(sched, now)
}

function scheduleOut() {
  const now = Date.now()
  const n = nextRun(now)
  const slot = nextSlot(sched, now)
  return {
    mode: sched.mode, every_hours: sched.every_hours, hour_utc: sched.hour_utc, weekday: sched.weekday,
    description: describe(sched), cron: cron(sched), enabled: !knobs.off,
    next_run_at: n == null ? null : iso(n), next_slot_at: slot == null ? null : iso(slot),
    next_tick_at: iso(nextTick(now)), tick_minutes: TICK_MIN,
    due: !knobs.off && !knobs.running && !!sched.run_requested_at,
    running_run_id: knobs.running ? 13 : null,
    run_requested_at: sched.run_requested_at, run_requested_by: sched.run_requested_by,
    updated_by: sched.updated_by, updated_at: sched.updated_at,
    can_edit: knobs.role === 'admin', history: history.slice(0, 8), problem: null,
  }
}

function scheduleWrite(method, path, body) {
  if (knobs.role !== 'admin') return [403, { detail: 'only LMNOP admins (LMNOP_ADMIN_EMAILS) can change the schedule or start a run' }]
  const now = Date.now()
  const actor = 'felipe@exowatt.com'
  if (path === '/schedule' && method === 'PUT') {
    const next = { ...sched, mode: body.mode, every_hours: body.every_hours ?? 6, hour_utc: body.hour_utc ?? 9, weekday: body.weekday ?? 0 }
    if (!['paused', 'every_n_hours', 'daily', 'weekly'].includes(next.mode) || ![1, 2, 3, 4, 6, 8, 12].includes(next.every_hours)) {
      return [422, { detail: [{ msg: 'invalid schedule' }] }]
    }
    if (describe(next) !== describe(sched)) {
      history.unshift({ at: iso(now), actor, action: 'schedule', detail: { from: describe(sched), to: describe(next) } })
      sched = { ...next, updated_by: actor, updated_at: iso(now) }
    }
    return [200, scheduleOut()]
  }
  if (path === '/run-now' && method === 'POST') {
    if (knobs.off) return [409, { detail: 'LMNOP is switched off (LMNOP_ENABLED=false): nothing can run' }]
    if (knobs.running) return [409, { detail: 'run 13 is still in progress; nothing else starts until it ends' }]
    if (!sched.run_requested_at) {
      sched = { ...sched, run_requested_at: iso(now), run_requested_by: actor }
      history.unshift({ at: iso(now), actor, action: 'run_now', detail: {} })
    }
    return [200, scheduleOut()]
  }
  if (path === '/run-now' && method === 'DELETE') {
    if (sched.run_requested_at) history.unshift({ at: iso(now), actor, action: 'cancel_run_now', detail: {} })
    sched = { ...sched, run_requested_at: null, run_requested_by: null }
    return [200, scheduleOut()]
  }
  return [405, { detail: 'Method Not Allowed' }]
}

function scheduleFields() {
  const o = scheduleOut()
  return {
    enabled: o.enabled && o.mode !== 'paused', schedule: o.cron, next_run_at: o.next_run_at,
    schedule_mode: o.mode, schedule_description: o.description, switched_off: knobs.off,
    run_requested_at: o.run_requested_at, run_requested_by: o.run_requested_by,
    next_tick_at: o.next_tick_at, tick_minutes: TICK_MIN,
  }
}

const gh = (repo, n) => `https://github.com/${repo}/pull/${n}`
const ci = (id, n) => `https://ci.dev.exowatt.com/repos/${id}/pipeline/${n}`

function findings() {
  const { now } = clock()
  return [
    {
      repo: 'Exowatt-EMS/site-controller', kind: 'failing', score: 91.4, repo_id: 14,
      headline: 'fails 38% of runs on main; 4 of the last 10 went red at the test step',
      metrics: { runs: 54, fail_rate: 0.38, flake_count: 2, p50_duration_s: 240, p95_duration_s: 1310, queue_wait_p95_s: 95, ci_minutes: 812, worst_step: 'test', top_failing_tests: ['test_modbus_poll', 'test_bess_handshake'] },
      sample_pipelines: [{ number: 411, status: 'failure', url: ci(14, 411) }, { number: 409, status: 'failure', url: ci(14, 409) }, { number: 406, status: 'success', url: ci(14, 406) }],
      eligible_today: true, blocked_reason: null,
    },
    {
      repo: 'Exowatt-EMS/site-controller', kind: 'flaky', score: 73.9,
      headline: '6 fail→pass reruns on the same commit, all in tests/integration/test_modbus_poll.py',
      metrics: { runs: 54, fail_rate: 0.38, flake_count: 6, p50_duration_s: 240, p95_duration_s: 1310, queue_wait_p95_s: 95, ci_minutes: 812, worst_step: 'test' },
      sample_pipelines: [{ number: 402, status: 'failure', url: ci(14, 402) }],
      eligible_today: true, blocked_reason: null,
    },
    {
      repo: 'Exowatt-Labs/forca', kind: 'slow', score: 82.2,
      headline: 'p95 run is 38m 20s, 3.1× the fleet median; the Electron build is 71% of it',
      metrics: { runs: 31, fail_rate: 0.06, flake_count: 0, p50_duration_s: 1260, p95_duration_s: 2300, queue_wait_p95_s: 140, ci_minutes: 1490, worst_step: 'build' },
      sample_pipelines: [{ number: 1207, status: 'success', url: ci(33, 1207) }, { number: 1203, status: 'success', url: ci(33, 1203) }],
      eligible_today: true, blocked_reason: null,
    },
    {
      repo: 'Exowatt-EMS/cloud-ems-api', kind: 'flaky', score: 77.1,
      headline: '9 fail→pass reruns on the same commit; test_timescale_rollup flips under parallel workers',
      metrics: { runs: 88, fail_rate: 0.17, flake_count: 9, p50_duration_s: 410, p95_duration_s: 760, queue_wait_p95_s: 60, ci_minutes: 655, worst_step: 'test' },
      sample_pipelines: [{ number: 2290, status: 'failure', url: ci(21, 2290) }, { number: 2288, status: 'success', url: ci(21, 2288) }, { number: 2281, status: 'failure', url: ci(21, 2281) }],
      eligible_today: true, blocked_reason: null,
    },
    {
      repo: 'Exowatt-Labs/proxmox-management', kind: 'queue_hog', score: 64.3,
      headline: 'holds 4 agent slots for 22 minutes on every push; 18 runs queued behind it this week',
      metrics: { runs: 42, fail_rate: 0.02, flake_count: 0, p50_duration_s: 980, p95_duration_s: 1330, queue_wait_p95_s: 410, ci_minutes: 1240, worst_step: 'matrix' },
      sample_pipelines: [{ number: 870, status: 'success', url: ci(8, 870) }],
      eligible_today: true, blocked_reason: null,
    },
    {
      repo: 'Exowatt-EMS/cloud-ems-ui', kind: 'failing', score: 58.6,
      headline: 'fails 22% of runs since the eslint 10 bump; lint is red on 9 of them',
      metrics: { runs: 47, fail_rate: 0.22, flake_count: 1, p50_duration_s: 300, p95_duration_s: 520, queue_wait_p95_s: 48, ci_minutes: 301, worst_step: 'lint' },
      sample_pipelines: [{ number: 3011, status: 'failure', url: ci(22, 3011) }, { number: 3008, status: 'failure', url: ci(22, 3008) }],
      eligible_today: true, blocked_reason: null,
    },
    {
      repo: 'Exowatt-ExoDyne/exodyne-sim', kind: 'slow', score: 49.2,
      headline: 'p95 run is 26m; MuJoCo rollouts in test run serially on one core',
      metrics: { runs: 19, fail_rate: 0.11, flake_count: 0, p50_duration_s: 1100, p95_duration_s: 1580, queue_wait_p95_s: 75, ci_minutes: 401, worst_step: 'test' },
      sample_pipelines: [{ number: 96, status: 'success', url: ci(51, 96) }],
      eligible_today: true, blocked_reason: null,
    },
    {
      repo: 'Exowatt-Labs/bingo', kind: 'flaky', score: 70.4,
      headline: '6 fail→pass reruns on the same commit; test_sync_people races on a shared tmp dir',
      metrics: { runs: 63, fail_rate: 0.14, flake_count: 6, p50_duration_s: 180, p95_duration_s: 290, queue_wait_p95_s: 40, ci_minutes: 214, worst_step: 'test' },
      sample_pipelines: [{ number: 512, status: 'failure', url: ci(5, 512) }],
      eligible_today: false, blocked_reason: 'pr_opened_today',
    },
    {
      repo: 'exowatt-oss/cicd', kind: 'slow', score: 52.7,
      headline: 'p95 run is 14m; the frontend build never hits the npm cache',
      metrics: { runs: 71, fail_rate: 0.04, flake_count: 0, p50_duration_s: 520, p95_duration_s: 840, queue_wait_p95_s: 55, ci_minutes: 690, worst_step: 'frontend' },
      sample_pipelines: [{ number: 388, status: 'success', url: ci(3, 388) }],
      eligible_today: false, blocked_reason: 'open_pr_exists',
    },
  ].map((f) => ({ ...f, generated_at: iso(now - 4 * 60_000) }))
}

function prs() {
  const { lastRun } = clock()
  const t = (dayBack, mins) => lastRun - dayBack * D + mins * 60_000
  const p = (repo, number, title, dayBack, mins, state, kinds, run_id, ci_state) => ({
    repo, number, url: gh(repo, number), title, opened_at: iso(t(dayBack, mins)), day: dayOf(t(dayBack, mins)),
    state, kinds, run_id, ci_state,
  })
  return [
    p('Exowatt-Labs/bingo', 88, 'LMNOP: give each xdist worker its own tmp dir in test_sync_people', 0, 14, 'open', ['flaky'], 12, 'pending'),
    p('Exowatt-EMS/site-ems-ui', 412, 'LMNOP: pin @vitest/browser to 4.1.9 (4.1.10 broke --shard)', 0, 21, 'merged', ['failing'], 12, 'success'),
    p('Exowatt-Labs/feads', 203, 'LMNOP: cache uv downloads in the Dagger build', 0, 29, 'open', ['slow'], 12, 'success'),
    p('exowatt-oss/cicd', 57, 'LMNOP: restore the npm cache mount for the frontend step', 1, 12, 'open', ['slow'], 11, 'failure'),
    p('Exowatt-Labs/tuesday', 1290, 'LMNOP: wait for Postgres readiness before migrations in CI', 1, 18, 'merged', ['failing', 'flaky'], 11, 'success'),
    p('exowatt-oss/gh-pr-reviewer', 77, 'LMNOP: retry the GitHub search API on 502 in the poller test', 1, 25, 'closed', ['flaky'], 11, 'success'),
    p('Exowatt-EMS/deployments', 640, 'LMNOP: split the ansible lint matrix so it stops holding 6 slots', 2, 16, 'merged', ['queue_hog'], 10, 'success'),
    p('Exowatt-Labs/proxmox-management', 301, 'LMNOP: run terraform validate once, not per environment', 3, 11, 'merged', ['slow', 'queue_hog'], 9, 'success'),
    p('Exowatt-EMS/cloud-ems-api', 2271, 'LMNOP: freeze time in test_billing_window', 4, 9, 'merged', ['flaky'], 8, 'success'),
    p('Exowatt-Labs/forca', 1188, 'LMNOP: skip the notarization dry run on pull requests', 5, 22, 'closed', ['slow'], 7, 'failure'),
  ]
}

const SUMMARY_MD = `## 3 PRs from 9 candidates

Ranked the last 7 days of Roadrunner history (412 pipelines across 38 repos). Opened one PR in each of the three repos where the cause was clear and the fix small.

**Opened**
- [Exowatt-Labs/bingo#88](https://github.com/Exowatt-Labs/bingo/pull/88): \`test_sync_people\` failed then passed on the same commit 6 times. Two xdist workers shared \`/tmp/bingo-sync\`; each now gets its own \`tmp_path\`.
- [Exowatt-EMS/site-ems-ui#412](https://github.com/Exowatt-EMS/site-ems-ui/pull/412): every run since Thursday is red at \`test\`. \`@vitest/browser\` 4.1.10 dropped \`--shard\`; pinned to 4.1.9 until upstream fixes it.
- [Exowatt-Labs/feads#203](https://github.com/Exowatt-Labs/feads/pull/203): p95 19m 10s, 80% of it re-downloading wheels. Mounted the uv cache in the Dagger build.

**Skipped**
- \`exowatt-oss/cicd\`: LMNOP PR #57 is still open, so it gets follow-ups, not a second PR.
- \`Exowatt-EMS/site-controller\`: the failing runs line up with the HIL bench being offline, not with a code change. Worth a human look.
- \`Exowatt-Labs/forca\`: slow, but the build is the Electron packaging itself; no small fix.

| Repo | Kind | Before (p95) | Expected |
|---|---|---|---|
| feads | slow | 19m 10s | about 7m |
| site-ems-ui | failing | 100% red | green |
`

function runs() {
  const { lastRun } = clock()
  const r = (id, dayBack, status, trigger, candidates, prs_opened, cost_usd, mins, summary) => ({
    id, started_at: iso(lastRun - dayBack * D + (trigger === 'manual' ? 5.5 * H : 0)),
    finished_at: status === 'running' ? null : iso(lastRun - dayBack * D + (trigger === 'manual' ? 5.5 * H : 0) + mins * 60_000),
    status, trigger, candidates, prs_opened, skipped: candidates - prs_opened, model: 'claude-opus', cost_usd, summary,
  })
  return [
    r(12, 0, 'succeeded', 'cron', 9, 3, 3.12, 34, SUMMARY_MD),
    r(11, 1, 'succeeded', 'cron', 8, 3, 2.71, 29, '## 3 PRs from 8 candidates\n\nOpened PRs in **cicd**, **tuesday** and **gh-pr-reviewer**. Skipped five repos whose failures were infrastructure, not code.'),
    r(10, 2, 'partial', 'cron', 7, 1, 1.94, 41, '## 1 PR, then the gateway timed out\n\nOpened [Exowatt-EMS/deployments#640](https://github.com/Exowatt-EMS/deployments/pull/640). The model call for the next candidate timed out twice; the rest wait for tomorrow.'),
    r(9, 3, 'succeeded', 'cron', 6, 1, 1.48, 22, 'One PR: **proxmox-management** runs `terraform validate` once instead of per environment.'),
    r(8, 3, 'succeeded', 'manual', 5, 1, 1.12, 18, 'Manual run after the analyzer fix. One PR in **cloud-ems-api**.'),
    r(7, 5, 'failed', 'cron', 0, 0, 0.21, 2, "Couldn't read Roadrunner history: the collector database was in recovery. No PRs."),
    r(6, 6, 'succeeded', 'cron', 4, 1, 0.98, 15, null),
  ]
}

function summary(kind) {
  const { lastRun, now } = clock()
  if (kind === 'empty' || kind === 'quiet') {
    return {
      last_run: null, window_days: 7,
      totals: { runs: 0, prs_opened: 0, prs_merged: 0, repos_touched: 0 },
      today: { date: dayOf(now), prs_opened: 0, repos_with_pr_today: [] },
      github_app: { configured: kind !== 'empty', slug: 'exowatt-lmnop' },
      problems: kind === 'empty' ? ['LMNOP GitHub App not configured (LMNOP_APP_ID / LMNOP_APP_KEY_B64): no PRs can be opened'] : [],
      ...scheduleFields(),
    }
  }
  const last = knobs.running
    ? { ...runs()[0], id: 13, started_at: iso(now - 12 * 60_000), finished_at: null, status: 'running', prs_opened: 1, candidates: 8, skipped: 0, cost_usd: null, summary: null }
    : runs()[0]
  return {
    last_run: last, window_days: 7,
    totals: { runs: 12, prs_opened: 31, prs_merged: 20, repos_touched: 17 },
    today: { date: dayOf(lastRun), prs_opened: 3, repos_with_pr_today: ['Exowatt-Labs/bingo', 'Exowatt-EMS/site-ems-ui', 'Exowatt-Labs/feads'] },
    github_app: { configured: true, slug: 'exowatt-lmnop' },
    ...scheduleFields(),
  }
}

function lmnop(path, query, method = 'GET', body = {}) {
  const s = scenario
  if (s === 'missing') return [404, { detail: 'Not Found' }]
  if (s === 'error') return [500, { detail: 'lmnop store unavailable: connection refused' }]
  const empty = s === 'empty' || s === 'quiet'
  if (method !== 'GET') return scheduleWrite(method, path, body)
  if (path === '/summary') return [200, summary(s)]
  if (path === '/schedule') return [200, scheduleOut()]
  if (path === '/findings') {
    const all = s === 'quiet' ? [] : findings()
    return [200, { generated_at: iso(Date.now() - 4 * 60_000), window_days: Number(query.get('window_days') ?? 7), findings: all.map(({ generated_at, ...f }) => f) }]
  }
  if (path === '/prs') return [200, { prs: empty ? [] : prs() }]
  if (path === '/runs') return [200, { runs: empty ? [] : runs() }]
  const m = path.match(/^\/runs\/(\d+)$/)
  if (m) {
    const run = runs().find((r) => r.id === Number(m[1]))
    if (!run) return [404, { detail: 'run not found' }]
    const t0 = Date.parse(run.started_at)
    const log = [
      'run-start (cron): window 7 days, 412 pipelines, 38 repos',
      'findings: 9 candidates (5 eligible after the per-repo gate)',
      'Exowatt-Labs/bingo: reading logs for #512 (step test)',
      'Exowatt-Labs/bingo: root cause: shared /tmp/bingo-sync across xdist workers',
      'open-pr Exowatt-Labs/bingo: ok → #88',
      'exowatt-oss/cicd: refused by gate (open_pr_exists #57)',
      'open-pr Exowatt-EMS/site-ems-ui: ok → #412',
      'open-pr Exowatt-Labs/feads: ok → #203',
      'run-finish: succeeded, 3 PRs',
    ].map((msg, i) => ({ at: iso(t0 + i * 3.5 * 60_000), msg }))
    return [200, { ...run, findings: findings().slice(0, 3), prs: prs().filter((p) => p.run_id === run.id), log }]
  }
  if (path === '/backronym') return [200, { index: 0, text: 'LMNOP Mends Nightly Obstinate Pipelines', words: ['LMNOP', 'Mends', 'Nightly', 'Obstinate', 'Pipelines'] }]
  return [404, { detail: 'Not Found' }]
}

function shell(path) {
  if (path === '/auth/me') return [200, { email: 'felipe@exowatt.com', name: 'Felipe Arce', picture: null }]
  if (path === '/status') {
    const at = iso(Date.now())
    return [200, [
      { key: 'woodpecker', label: 'Woodpecker', state: 'connected', latency_ms: 42, checked_at: at, env_hint: [] },
      { key: 'scaleset', label: 'Scale-set listener', state: 'connected', latency_ms: 18, checked_at: at, env_hint: [] },
      { key: 'tempo', label: 'Tempo', state: 'connected', latency_ms: 61, checked_at: at, env_hint: [] },
      { key: 'loki', label: 'Loki', state: 'connected', latency_ms: 55, checked_at: at, env_hint: [] },
    ]]
  }
  if (path === '/outage') return [200, { configured: false }]
  return [404, { detail: 'Not Found' }]
}

http
  .createServer((req, res) => {
    const url = new URL(req.url ?? '/', `http://localhost:${PORT}`)
    if (url.pathname === '/__scenario') {
      const q = url.searchParams
      scenario = q.get('name') ?? scenario
      if (q.has('role')) knobs.role = q.get('role') === 'reader' ? 'reader' : 'admin'
      if (q.has('running')) knobs.running = q.get('running') === '1'
      if (q.has('off')) knobs.off = q.get('off') === '1'
      if (q.get('reset') === '1') {
        sched = DEFAULT_SCHED()
        history.length = 0
      }
      res.writeHead(200, { 'content-type': 'text/plain' }).end(`scenario=${scenario} ${JSON.stringify(knobs)} ${describe(sched)}\n`)
      return
    }
    const send = ([status, body]) => {
      res.writeHead(status, { 'content-type': 'application/json' }).end(JSON.stringify(body))
    }
    if (url.pathname.startsWith('/api/lmnop')) {
      const chunks = []
      req.on('data', (c) => chunks.push(c))
      req.on('end', () => {
        let body = {}
        try {
          body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString('utf8')) : {}
        } catch {
          return send([400, { detail: 'bad JSON' }])
        }
        const out = lmnop(url.pathname.slice('/api/lmnop'.length) || '/', url.searchParams, req.method ?? 'GET', body)
        if (scenario === 'loading') setTimeout(() => send(out), 600_000)
        else send(out)
      })
      return
    }
    if (url.pathname.startsWith('/api')) return send(shell(url.pathname.slice(4)))
    send([404, { detail: 'Not Found' }])
  })
  .listen(PORT, () => console.log(`lmnop fixtures on :${PORT} (scenario ${scenario})`))
