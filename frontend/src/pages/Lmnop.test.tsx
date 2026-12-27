import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/client'
import {
  useLmnopFindings,
  useLmnopPrs,
  useLmnopRun,
  useLmnopRuns,
  useLmnopSummary,
  type LmnopFindingsOut,
  type LmnopPr,
  type LmnopRunSummary,
  type LmnopSummary,
} from '@/api/lmnop'
import { BACKRONYMS, LAST_BACKRONYM_KEY } from '@/lib/lmnop'

import { LmnopPage } from './Lmnop'

vi.mock('@/api/lmnop', () => ({
  useLmnopSummary: vi.fn(),
  useLmnopFindings: vi.fn(),
  useLmnopPrs: vi.fn(),
  useLmnopRuns: vi.fn(),
  useLmnopRun: vi.fn(),
}))

const ok = <T,>(data: T) => ({ data, isError: false, error: null, isPlaceholderData: false, refetch: vi.fn() }) as never
const failed = (status: number, detail = 'boom') =>
  ({ data: undefined, isError: true, error: new ApiError(status, { detail }), isPlaceholderData: false, refetch: vi.fn() }) as never
const pending = () => ({ data: undefined, isError: false, error: null, isPlaceholderData: false, refetch: vi.fn() }) as never

const now = Date.now()
const iso = (t: number) => new Date(t).toISOString()

const RUN: LmnopRunSummary = {
  id: 12,
  started_at: iso(now - 14 * 3600_000),
  finished_at: iso(now - 13.5 * 3600_000),
  status: 'succeeded',
  trigger: 'cron',
  candidates: 9,
  prs_opened: 3,
  skipped: 6,
  model: 'claude-opus',
  cost_usd: 3.12,
  summary: '## 3 PRs from 9 candidates\n\nOpened [bingo#88](https://github.com/Exowatt-Labs/bingo/pull/88).',
}

const SUMMARY: LmnopSummary = {
  enabled: true,
  schedule: '0 9 * * *',
  next_run_at: iso(now + 9 * 3600_000),
  last_run: RUN,
  window_days: 7,
  totals: { runs: 12, prs_opened: 31, prs_merged: 20, repos_touched: 17 },
  today: { date: iso(now).slice(0, 10), prs_opened: 3, repos_with_pr_today: ['Exowatt-Labs/bingo'] },
  github_app: { configured: true, slug: 'exowatt-lmnop' },
}

const metrics = {
  runs: 54,
  fail_rate: 0.38,
  flake_count: 6,
  p50_duration_s: 240,
  p95_duration_s: 1310,
  queue_wait_p95_s: 95,
  ci_minutes: 812,
  worst_step: 'test',
}

const FINDINGS: LmnopFindingsOut = {
  generated_at: iso(now - 60_000),
  window_days: 7,
  findings: [
    {
      repo: 'Exowatt-EMS/site-controller',
      kind: 'failing',
      score: 91,
      headline: 'fails 38% of runs on main',
      metrics,
      sample_pipelines: [{ number: 411, status: 'failure', url: 'https://ci.dev.exowatt.com/repos/14/pipeline/411' }],
      eligible_today: true,
      blocked_reason: null,
    },
    {
      repo: 'Exowatt-Labs/bingo',
      kind: 'flaky',
      score: 70,
      headline: '6 fail→pass reruns on the same commit',
      metrics,
      sample_pipelines: [],
      eligible_today: false,
      blocked_reason: 'pr_opened_today',
    },
  ],
}

const PRS: LmnopPr[] = [
  {
    repo: 'Exowatt-Labs/bingo',
    number: 88,
    url: 'https://github.com/Exowatt-Labs/bingo/pull/88',
    title: 'LMNOP: give each xdist worker its own tmp dir',
    opened_at: iso(now - 13 * 3600_000),
    day: iso(now).slice(0, 10),
    state: 'open',
    kinds: ['flaky'],
    run_id: 12,
    ci_state: 'pending',
  },
]

function renderPage() {
  return render(
    <MemoryRouter>
      <LmnopPage />
    </MemoryRouter>,
  )
}

function populated() {
  vi.mocked(useLmnopSummary).mockReturnValue(ok(SUMMARY))
  vi.mocked(useLmnopFindings).mockReturnValue(ok(FINDINGS))
  vi.mocked(useLmnopPrs).mockReturnValue(ok({ prs: PRS }))
  vi.mocked(useLmnopRuns).mockReturnValue(ok({ runs: [RUN] }))
  vi.mocked(useLmnopRun).mockReturnValue(pending())
}

const heroText = () => screen.getByRole('button', { name: /show another expansion/i }).textContent ?? ''

/** jsdom's storage is shadowed by Node's own (unconfigured) localStorage on newer Nodes; use a plain one. */
function memoryStorage(): Storage {
  const m = new Map<string, string>()
  return {
    get length() {
      return m.size
    },
    clear: () => m.clear(),
    getItem: (k) => m.get(k) ?? null,
    key: (i) => [...m.keys()][i] ?? null,
    removeItem: (k) => void m.delete(k),
    setItem: (k, v) => void m.set(k, String(v)),
  }
}

beforeEach(() => {
  vi.stubGlobal('localStorage', memoryStorage())
  vi.mocked(useLmnopRun).mockReturnValue(pending())
})

describe('LmnopPage', () => {
  it('shows a different expansion on every visit, and rerolls', () => {
    populated()
    const seen: string[] = []
    for (let i = 0; i < 6; i++) {
      const { unmount } = renderPage()
      const text = heroText()
      expect(BACKRONYMS.some((b) => text.startsWith(b.text))).toBe(true)
      if (seen.length) expect(text).not.toBe(seen[seen.length - 1])
      seen.push(text)
      expect(localStorage.getItem(LAST_BACKRONYM_KEY)).toMatch(/^\d+$/)
      unmount()
    }
    renderPage()
    const before = heroText()
    fireEvent.click(screen.getByRole('button', { name: 'Another' }))
    expect(heroText()).not.toBe(before)
  })

  it('renders the populated page: status, targets, PRs and the newest run summary', () => {
    populated()
    renderPage()
    expect(screen.getByText('Succeeded')).toBeInTheDocument()
    expect(screen.getByText('1 PR per repo per day')).toBeInTheDocument()
    expect(screen.getByText(/^in \d+h/)).toBeInTheDocument()

    const targets = screen.getByRole('region', { name: "Today's targets" })
    expect(within(targets).getByText('site-controller')).toBeInTheDocument()
    expect(within(targets).getAllByText('Eligible').length).toBeGreaterThan(0)
    expect(within(targets).getAllByText('PR opened today').length).toBeGreaterThan(0)
    expect(within(targets).getByRole('link', { name: /#411/ })).toHaveAttribute(
      'href',
      'https://ci.dev.exowatt.com/repos/14/pipeline/411',
    )

    const prs = screen.getByRole('region', { name: 'Pull requests' })
    expect(within(prs).getByText('Today')).toBeInTheDocument()
    expect(within(prs).getByRole('link', { name: /give each xdist worker/ })).toHaveAttribute('href', PRS[0].url)

    const runs = screen.getByRole('region', { name: 'Runs' })
    expect(within(runs).getByRole('heading', { name: '3 PRs from 9 candidates' })).toBeInTheDocument()
    expect(within(runs).getByRole('button', { expanded: true })).toBeInTheDocument()
  })

  it('says why LMNOP closed one of its own PRs', () => {
    populated()
    const stuck: LmnopPr = {
      ...PRS[0],
      repo: 'Exowatt-Labs/phi',
      number: 126,
      url: 'https://github.com/Exowatt-Labs/phi/pull/126',
      title: 'LMNOP: stop the shrinkwrap flake',
      state: 'closed',
      ci_state: 'failure',
      closed_at: iso(now - 3600_000),
      close_reason: 'conflict',
    }
    vi.mocked(useLmnopPrs).mockReturnValue(ok({ prs: [...PRS, stuck] }))
    vi.mocked(useLmnopSummary).mockReturnValue(
      ok({ ...SUMMARY, totals: { ...SUMMARY.totals, prs_closed_stuck: 1 }, parallel: 2, repo_minutes: 25 }),
    )
    renderPage()
    const prs = screen.getByRole('region', { name: 'Pull requests' })
    const why = within(prs).getAllByText(/by LMNOP: conflicted/)
    expect(why.length).toBeGreaterThan(0)
    expect(why[0]).toHaveAttribute('title', expect.stringContaining('conflicted with the base branch'))
    expect(screen.getByText(/1 closed as stuck/)).toBeInTheDocument()
  })

  it('reflects the stored schedule: header, next run and the one-liner', () => {
    populated()
    const nextTick = iso(now + 7 * 60_000)
    const strip = () => screen.getByText('Next run').closest('div')!.parentElement!
    // every 6 hours
    vi.mocked(useLmnopSummary).mockReturnValue(
      ok({ ...SUMMARY, schedule: '0 */6 * * *', schedule_mode: 'every_n_hours', schedule_description: 'Every 6 hours' }),
    )
    const { unmount } = renderPage()
    expect(screen.getByRole('button', { name: /every 6 hours/i })).toHaveAttribute('aria-haspopup', 'dialog')
    expect(screen.getByText(/^Every 6 hours it reads a week of Roadrunner runs/)).toBeInTheDocument()
    unmount()
    // paused: no countdown
    vi.mocked(useLmnopSummary).mockReturnValue(
      ok({
        ...SUMMARY,
        enabled: false,
        schedule: '',
        next_run_at: null,
        schedule_mode: 'paused',
        schedule_description: 'Paused',
      }),
    )
    const paused = renderPage()
    expect(screen.getByRole('button', { name: /paused/i })).toBeInTheDocument()
    expect(within(strip()).getByText('Paused')).toBeInTheDocument()
    expect(within(strip()).getByText(/Runs only when started with Run now/)).toBeInTheDocument()
    expect(screen.getByText(/^When someone starts a run, it reads/)).toBeInTheDocument()
    paused.unmount()
    // Run now pending (even while paused): counts down to the next check
    vi.mocked(useLmnopSummary).mockReturnValue(
      ok({
        ...SUMMARY,
        enabled: false,
        schedule: '',
        schedule_mode: 'paused',
        schedule_description: 'Paused',
        next_run_at: nextTick,
        run_requested_at: iso(now - 60_000),
        run_requested_by: 'farce@exowatt.com',
      }),
    )
    const requested = renderPage()
    expect(screen.getByRole('button', { name: /paused, run requested/i })).toBeInTheDocument()
    expect(within(strip()).getByText(/^in \d+m/)).toBeInTheDocument()
    expect(within(strip()).getByText('Run now by farce · starts at the next check')).toBeInTheDocument()
    requested.unmount()
    // the env kill switch
    vi.mocked(useLmnopSummary).mockReturnValue(ok({ ...SUMMARY, enabled: false, switched_off: true, next_run_at: null }))
    renderPage()
    expect(screen.getByRole('button', { name: /switched off/i })).toBeInTheDocument()
    expect(within(strip()).getByText('Switched off')).toBeInTheDocument()
  })

  it('says when LMNOP has not run yet and the GitHub App is not connected', () => {
    vi.mocked(useLmnopSummary).mockReturnValue(
      ok({
        ...SUMMARY,
        last_run: null,
        totals: { runs: 0, prs_opened: 0, prs_merged: 0, repos_touched: 0 },
        today: { ...SUMMARY.today, prs_opened: 0, repos_with_pr_today: [] },
        github_app: { configured: false, slug: null },
      }),
    )
    vi.mocked(useLmnopFindings).mockReturnValue(ok({ ...FINDINGS, findings: [] }))
    vi.mocked(useLmnopPrs).mockReturnValue(ok({ prs: [] }))
    vi.mocked(useLmnopRuns).mockReturnValue(ok({ runs: [] }))
    renderPage()
    expect(screen.getByRole('heading', { name: "LMNOP hasn't run yet" })).toBeInTheDocument()
    expect(screen.getAllByText(/^First run/).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/your time$/).length).toBeGreaterThan(0)
    expect(screen.getByText("The LMNOP GitHub App isn't connected.")).toBeInTheDocument()
    expect(screen.getByText('Nothing to fix.')).toBeInTheDocument()
  })

  it('surfaces backend degradations instead of claiming all is well', () => {
    vi.mocked(useLmnopSummary).mockReturnValue(
      ok({
        ...SUMMARY,
        github_app: { configured: false, slug: 'exowatt-lmnop' },
        problems: [
          'DATABASE_URL not configured: no run history or PR ledger yet',
          'LMNOP GitHub App not configured (LMNOP_APP_ID / LMNOP_APP_KEY_B64): no PRs can be opened',
        ],
      }),
    )
    vi.mocked(useLmnopFindings).mockReturnValue(ok({ ...FINDINGS, findings: [], problem: 'Woodpecker is not configured' }))
    vi.mocked(useLmnopPrs).mockReturnValue(ok({ prs: [] }))
    vi.mocked(useLmnopRuns).mockReturnValue(ok({ runs: [] }))
    renderPage()
    expect(screen.getByText('DATABASE_URL not configured: no run history or PR ledger yet.')).toBeInTheDocument()
    // the GitHub App problem has its own notice, not a duplicate line
    expect(screen.queryByText(/LMNOP GitHub App not configured \(/)).toBeNull()
    expect(screen.getByText("The LMNOP GitHub App isn't connected.")).toBeInTheDocument()
    expect(screen.getByText(/Woodpecker is not configured/)).toBeInTheDocument()
    expect(screen.queryByText('Nothing to fix.')).toBeNull()
  })

  it('links a target to its repository page when the analyzer knows the repo id', () => {
    populated()
    vi.mocked(useLmnopFindings).mockReturnValue(
      ok({ ...FINDINGS, findings: [{ ...FINDINGS.findings[0], repo_id: 14, metrics: { ...metrics, top_failing_tests: ['test_modbus_poll'] } }] }),
    )
    renderPage()
    expect(screen.getByRole('link', { name: 'site-controller' })).toHaveAttribute('href', '/repos/14')
    expect(screen.getByText('test_modbus_poll')).toBeInTheDocument()
  })

  it('keeps the hero when the API is not deployed (404)', () => {
    vi.mocked(useLmnopSummary).mockReturnValue(failed(404, 'Not Found'))
    vi.mocked(useLmnopFindings).mockReturnValue(failed(404, 'Not Found'))
    vi.mocked(useLmnopPrs).mockReturnValue(failed(404, 'Not Found'))
    vi.mocked(useLmnopRuns).mockReturnValue(failed(404, 'Not Found'))
    renderPage()
    expect(heroText()).toMatch(/^LMNOP /)
    expect(screen.getByText("LMNOP's API isn't deployed yet")).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /retry/i })).toBeNull()
    expect(screen.getByRole('region', { name: 'How LMNOP works' })).toBeInTheDocument()
  })

  it('shows calm, retryable errors on a 500', () => {
    const summary = failed(500, 'lmnop store unavailable')
    vi.mocked(useLmnopSummary).mockReturnValue(summary)
    vi.mocked(useLmnopFindings).mockReturnValue(failed(500))
    vi.mocked(useLmnopPrs).mockReturnValue(ok({ prs: PRS }))
    vi.mocked(useLmnopRuns).mockReturnValue(failed(500))
    renderPage()
    expect(heroText()).toMatch(/^LMNOP /)
    expect(screen.getByText("Couldn't load LMNOP's status")).toBeInTheDocument()
    expect(screen.getByText(/answered 500: lmnop store unavailable/)).toBeInTheDocument()
    expect(screen.getByText("Couldn't load targets.")).toBeInTheDocument()
    expect(screen.getByText("Couldn't load run history.")).toBeInTheDocument()
    // what did load still shows
    expect(screen.getByRole('link', { name: /give each xdist worker/ })).toBeInTheDocument()
    fireEvent.click(screen.getAllByRole('button', { name: /retry/i })[0])
    expect((summary as unknown as { refetch: ReturnType<typeof vi.fn> }).refetch).toHaveBeenCalled()
  })
})
