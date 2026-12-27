import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter, useLocation, useNavigationType } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  usePrReviewerReviews,
  usePrReviewerSummary,
  type PrReviewerReviewsOut,
  type PrReviewerSummaryOut,
} from '@/api/prReviewer'
import type { UpstreamStatus } from '@/api/types'

import { PrReviewerPage } from './PrReviewer'

vi.mock('@/api/prReviewer', () => ({ usePrReviewerSummary: vi.fn(), usePrReviewerReviews: vi.fn() }))

const summaryHook = vi.mocked(usePrReviewerSummary)
const reviewsHook = vi.mocked(usePrReviewerReviews)

const upstream = (state: UpstreamStatus['state'], detail: string | null = null): UpstreamStatus => ({
  key: 'pr_reviewer',
  label: 'PR reviewer',
  state,
  detail,
  latency_ms: null,
  checked_at: '2026-10-07T20:30:00Z',
  env_hint: ['PR_REVIEWER_URL', 'PR_REVIEWER_STATS_TOKEN'],
})

function query<T>(data: T) {
  return { data, isPlaceholderData: false, isFetching: false, refetch: vi.fn() } as never
}

const LIVE: PrReviewerSummaryOut = {
  upstream: upstream('connected'),
  problem: null,
  stale: false,
  fetched_at: '2026-10-07T20:30:00Z',
  days: 30,
  generated_at: '2026-10-07T20:29:50Z',
  version: '0.9.3',
  model: 'sol',
  effort: 'xhigh',
  orgs: [{ org: 'Exowatt-Labs', installation_id: 1, repos_covered: 96, cutoff: '2026-08-30T14:00:00Z' }],
  poller: {
    state: 'running',
    last_poll_at: new Date().toISOString(),
    last_error: null,
    running: [{ repo: 'exowatt-oss/cicd', pr: 41, pr_url: 'https://github.com/exowatt-oss/cicd/pull/41', kind: 'full' }],
    queued: [],
  },
  budget: { monthly_cap_usd: 400, spend_usd: 40, window_reset_at: '2026-11-01T00:00:00Z', guard: 'paused_full' },
  totals: {
    reviews_posted: 40,
    billed_reviews: 42,
    cost_usd: 4.2,
    tokens_in: 1_000_000,
    tokens_out: 90_000,
    tokens_cached: 0,
    inline_comments: 96,
    skipped_total: 5,
    skipped: [
      { reason: 'bot', count: 3 },
      { reason: 'draft', count: 2 },
      { reason: 'too_large', count: 0 },
    ],
  },
  daily: [
    { date: '2026-10-06', reviews: 10, cost_usd: 1.1, skipped: 1 },
    { date: '2026-10-07', reviews: 30, cost_usd: 3.1, skipped: 4 },
  ],
  by_repo: [{ repo: 'exowatt-oss/cicd', url: 'https://github.com/exowatt-oss/cicd', reviews: 40, cost_usd: 4.2 }],
  derived: {
    cost_per_review: 0.1,
    p50_sample: 40,
    p50_complete: true,
    run_rate_days: 30,
    projected_monthly_usd: 4.2,
    copilot_usd_per_review: 0.43,
    copilot_estimate_usd: 17.2,
    saving_usd: 13,
    comments_per_review: 2.4,
  },
}

const FEED: PrReviewerReviewsOut = {
  upstream: upstream('connected'),
  problem: null,
  stale: false,
  next_before: '2026-10-06T00:00:00Z',
  reviews: [
    {
      id: '1',
      repo: 'exowatt-oss/cicd',
      pr: 41,
      pr_title: 'Add the PR Reviewer page',
      pr_url: 'https://github.com/exowatt-oss/cicd/pull/41',
      author: 'astherath',
      kind: 'full',
      cost_usd: 0.12,
      findings: { critical: 1, major: 0, minor: 2, suggestions: 0 },
      status: 'posted',
      review_url: 'https://github.com/exowatt-oss/cicd/pull/41#pullrequestreview-1',
    },
    { id: '2', repo: 'exowatt-oss/cicd', pr: 42, pr_title: 'Bump deps', status: 'skipped', skip_reason: 'bot' },
  ],
}

function howItWorks(): string {
  const heading = screen.getByText('How it works')
  let el: HTMLElement | null = heading
  while (el && !el.textContent?.includes('Skipped or held')) el = el.parentElement
  return el?.textContent ?? ''
}

/** Renders the page and a probe that shows the current `?search`, so tab sync is observable. */
function renderPage(path = '/pr-reviewer?tab=details') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <PrReviewerPage />
      <LocationProbe />
    </MemoryRouter>,
  )
}

function LocationProbe() {
  const loc = useLocation()
  const nav = useNavigationType()
  return <output data-testid="location">{`${nav} ${loc.search}`}</output>
}

beforeEach(() => {
  vi.clearAllMocks()
  reviewsHook.mockReturnValue(query(FEED))
})

describe('PrReviewerPage', () => {
  it('says the reviewer API is unavailable and still explains how it works', () => {
    summaryHook.mockReturnValue(
      query({
        upstream: upstream('error', 'HTTP 404'),
        problem: { upstream: 'pr_reviewer', reason: 'http', detail: "The reviewer's stats API isn't deployed yet (HTTP 404 from /api/v1/stats)." },
        stale: false,
        days: 30,
        orgs: [],
        daily: [],
        by_repo: [],
      } satisfies PrReviewerSummaryOut),
    )
    renderPage()
    expect(screen.getByText('Reviewer API unavailable')).toBeInTheDocument()
    expect(screen.getByText(/isn't deployed yet/)).toBeInTheDocument()
    expect(screen.getByText('How it works')).toBeInTheDocument()
    expect(screen.getAllByText('no-ai-review').length).toBeGreaterThan(0)
    expect(screen.getByText('@exowatt-pr-reviewer review')).toBeInTheDocument()
    expect(screen.queryByText('Reviews posted · 30d')).not.toBeInTheDocument()
    // Wingman v2 facts for all three orgs, none of the stale Sol-xhigh copy
    const how = howItWorks()
    expect(how).toContain('Exowatt-Labs, Exowatt-EMS and Exowatt-PhysicalAI')
    expect(how).toContain('Graft v2 L14 router')
    expect(how).toContain('fast lane (GPT-6.1 Terra)')
    expect(how).toContain('1.5\u00a0s apart')
    expect(how).toContain('No size cap')
    expect(how).toContain('front-door')
    expect(how).toContain('/review')
    expect(how).not.toMatch(/too large|fifth billed|xhigh/)
  })

  it('names a missing configuration plainly', () => {
    summaryHook.mockReturnValue(
      query({
        upstream: upstream('unconfigured'),
        problem: { upstream: 'pr_reviewer', reason: 'unconfigured', detail: 'Waiting for PR_REVIEWER_URL to be configured.' },
        stale: false,
        days: 30,
        orgs: [],
        daily: [],
        by_repo: [],
      } satisfies PrReviewerSummaryOut),
    )
    renderPage()
    expect(screen.getByText("PR reviewer isn't connected yet")).toBeInTheDocument()
  })

  it('shows status, budget, KPIs and the review feed', () => {
    summaryHook.mockReturnValue(query(LIVE))
    renderPage()
    expect(screen.getByText('GPT-6.1 Sol · xhigh')).toBeInTheDocument()
    expect(screen.getByText('Polling')).toBeInTheDocument()
    expect(screen.getByText('Full reviews paused')).toBeInTheDocument()
    expect(screen.getByRole('meter', { name: /monthly cap/ })).toHaveAttribute('aria-valuenow', '40')
    expect(screen.getByText('Saved vs Copilot')).toBeInTheDocument()
    expect(screen.getByText('$13.00')).toBeInTheDocument()
    expect(screen.getByText('1 running · 0 queued')).toBeInTheDocument()
    expect(screen.getByText('None skipped as too large.')).toBeInTheDocument()

    const table = screen.getAllByRole('table')[0]
    expect(within(table).getByText('Add the PR Reviewer page')).toBeInTheDocument()
    expect(within(table).getByTitle('Open the review on GitHub')).toHaveAttribute(
      'href',
      'https://github.com/exowatt-oss/cicd/pull/41#pullrequestreview-1',
    )
    expect(within(table).getAllByText('critical').length).toBeGreaterThan(0)
    expect(within(table).getByText('Bot author')).toBeInTheDocument()
    expect(reviewsHook).toHaveBeenCalledWith(expect.objectContaining({ before: null, repo: null, status: null }))
  })

  it('shows the time of the latest poller error so historical failures can be aged', () => {
    const lastErrorAt = new Date().toISOString()
    summaryHook.mockReturnValue(
      query({
        ...LIVE,
        poller: {
          ...LIVE.poller!,
          last_error: 'InternalServerError: gateway temporarily unavailable',
          last_error_at: lastErrorAt,
        },
      }),
    )
    renderPage()
    const error = screen.getByText('InternalServerError: gateway temporarily unavailable')
    const block = error.closest('div')
    expect(block?.textContent).toContain('Last error')
    expect(block?.querySelector('time')).toHaveAttribute('dateTime', lastErrorAt)
  })

  it('shows Wingman v2: engine headline, router detail, cached share and spend by model', () => {
    summaryHook.mockReturnValue(
      query({
        ...LIVE,
        model: 'Wingman v2 (A57)',
        effort: 'medium',
        orgs: [
          ...LIVE.orgs,
          { org: 'Exowatt-EMS', installation_id: 2, repos_covered: 23, cutoff: null },
          { org: 'Exowatt-PhysicalAI', installation_id: 3, repos_covered: 14, cutoff: null },
        ],
        totals: { ...LIVE.totals!, tokens_in: 14_600_000, tokens_cached: 6_132_000, tokens_out: 90_000 },
        engine: {
          name: 'v2_a57',
          label: 'Wingman v2 (A57)',
          router: 'Graft v2 L14 CPU',
          router_status: 'fallback_sol_lanes',
          models: ['sol', 'luna', 'terra'],
          kv_stagger_s: 1.5,
        },
        by_model: [
          { model: 'sol', calls: 120, cost_usd: 3.6, tokens_in: 10_000_000, tokens_out: 70_000, tokens_cached: 5_000_000 },
          { model: 'terra', calls: 30, cost_usd: 0.5, tokens_in: 3_000_000, tokens_out: 15_000, tokens_cached: 900_000 },
          { model: 'luna', calls: 80, cost_usd: 0.1, tokens_in: 1_600_000, tokens_out: 5_000, tokens_cached: 0 },
        ],
        derived: { ...LIVE.derived!, cache_hit_pct: 42 },
      }),
    )
    renderPage()
    const status = screen.getByRole('region', { name: 'Reviewer status' })
    expect(within(status).getByText('Wingman v2 (A57)')).toBeInTheDocument()
    expect(screen.queryByText(/· medium/)).not.toBeInTheDocument()
    expect(screen.getByText('Graft v2 L14 router · Sol / Luna / Terra · 1.5s KV stagger')).toBeInTheDocument()
    expect(screen.getByText("Graft ONNX trunk isn't hydrated on this host, so chunks run on the safe Sol lanes.")).toBeInTheDocument()
    expect(screen.queryByText(/not on host/)).not.toBeInTheDocument()
    expect(screen.getByText('14.6M in (42% cached) · 90k out')).toBeInTheDocument()
    expect(screen.getByText('Spend by model')).toBeInTheDocument()
    const models = screen.getByRole('list', { name: 'Reviewer spend, by model' })
    expect(within(models).getAllByRole('listitem').map((r) => r.textContent)).toEqual([
      'GPT-6.1 Sol120 calls · 50% cached$3.60',
      'GPT-6.1 Terra30 calls · 30% cached$0.50',
      'GPT-5.6 Luna80 calls$0.10',
    ])
    expect(howItWorks()).toContain('Exowatt-Labs, Exowatt-EMS and Exowatt-PhysicalAI')
  })

  it('keeps the legacy layout when the reviewer sends no engine or model breakdown', () => {
    summaryHook.mockReturnValue(query(LIVE))
    renderPage()
    expect(screen.queryByText('Spend by model')).not.toBeInTheDocument()
    expect(screen.getByText('1M tokens in · 90k out')).toBeInTheDocument()
    expect(screen.queryByText(/KV stagger/)).not.toBeInTheDocument()
  })

  it('reports spend above the Copilot estimate as such', () => {
    summaryHook.mockReturnValue(query({ ...LIVE, derived: { ...LIVE.derived!, saving_usd: -2.5 } }))
    renderPage()
    expect(screen.getByText('More than Copilot')).toBeInTheDocument()
    expect(screen.getByText('$2.50')).toBeInTheDocument()
  })

  it('drops columns the reviewer does not fill and names a placeholder org quietly', () => {
    summaryHook.mockReturnValue(
      query({
        ...LIVE,
        orgs: [...LIVE.orgs, { org: 'Exowatt-EMS', installation_id: null, repos_covered: null, cutoff: null }],
        derived: { ...LIVE.derived!, run_rate_days: 1 },
      }),
    )
    reviewsHook.mockReturnValue(
      query({
        ...FEED,
        reviews: [{ ...FEED.reviews[0], findings: null, wait_s: null, latency_s: 83 }, FEED.reviews[1]],
      }),
    )
    renderPage()
    expect(screen.getByText('placeholder · no app')).toHaveClass('text-muted')
    expect(screen.queryByText('app not installed')).not.toBeInTheDocument()
    expect(screen.getByText('early estimate · run rate over 1 day')).toBeInTheDocument()
    const table = screen.getAllByRole('table')[0]
    expect(within(table).queryByText('Findings')).not.toBeInTheDocument()
    expect(within(table).queryByText('No findings')).not.toBeInTheDocument()
    expect(within(table).getByText('Review time')).toBeInTheDocument()
    expect(within(table).getAllByText('1m 23s').length).toBeGreaterThan(0)
  })

})

// ----------------------------------------------------------------- Overview

const AGO = (min: number) => new Date(Date.now() - min * 60_000).toISOString()

const V2: PrReviewerSummaryOut = {
  ...LIVE,
  model: 'Wingman v2 (A57)',
  effort: 'medium',
  orgs: [
    { org: 'Exowatt-Labs', installation_id: 1, repos_covered: 96, cutoff: null },
    { org: 'Exowatt-EMS', installation_id: 2, repos_covered: 23, cutoff: null },
    { org: 'Exowatt-PhysicalAI', installation_id: 3, repos_covered: 14, cutoff: null },
    { org: 'Exowatt-ExoDyne', installation_id: null, repos_covered: null, cutoff: null },
  ],
  poller: {
    ...LIVE.poller!,
    last_poll_at: AGO(0.5),
    last_error: 'GitHub 502: Bad Gateway',
    last_error_at: AGO(28),
  },
  budget: { monthly_cap_usd: 1500, spend_usd: 412, window_reset_at: '2027-01-01T00:00:00Z', guard: 'ok' },
  totals: { ...LIVE.totals!, tokens_in: 14_600_000, tokens_cached: 6_132_000 },
  engine: {
    name: 'v2_a57',
    label: 'Wingman v2 (A57)',
    router: 'Graft v2 L14 CPU',
    router_status: 'active',
    models: ['sol', 'terra', 'luna'],
    kv_stagger_s: 1.5,
    graft_load_ms: 412.7,
  },
  by_model: [
    { model: 'sol', calls: 120, cost_usd: 3.6, tokens_in: 10_000_000, tokens_out: 70_000, tokens_cached: 5_000_000 },
    { model: 'terra', calls: 30, cost_usd: 0.5, tokens_in: 3_000_000, tokens_out: 15_000, tokens_cached: 900_000 },
  ],
  routing: {
    classified_reviews: 42,
    graft_classified: 35,
    fallback_reviews: 7,
    tiers: { T0: 11, T1: 8, T2: 23 },
    graft_cpu_ms_p50: 24.8,
    graft_cpu_ms_p95: 48.2,
    graft_cpu_ms_avg: 27.1,
    total_hunks: 318,
  },
  derived: { ...LIVE.derived!, copilot_usd_per_review: 1.26, copilot_estimate_usd: 50.4, saving_usd: 46.2, cache_hit_pct: 42 },
}

const JOURNEYS: PrReviewerReviewsOut = {
  ...FEED,
  reviews: [
    {
      id: 'j1',
      repo: 'exowatt-oss/cicd',
      pr: 210,
      pr_title: 'Route the squad lane',
      pr_url: 'https://github.com/exowatt-oss/cicd/pull/210',
      status: 'posted',
      review_url: 'https://github.com/exowatt-oss/cicd/pull/210#pullrequestreview-9',
      latency_s: 11.4,
      cost_usd: 0.0242,
      tokens_in: 1000,
      tokens_cached: 480,
      findings: { critical: 1, major: 2, minor: 0, suggestions: 3 },
      engine: 'v2_a57',
      route: { tier: 'T2', source: 'graft_v2', p_chunk: 0.81, hunks: 6, cpu_ms: 24.2, workers: 3, models: ['sol', 'luna'] },
    },
    {
      id: 'j2',
      repo: 'Exowatt-EMS/site-controller',
      pr: 77,
      pr_title: 'Only lockfiles and a binary',
      status: 'posted',
      cost_usd: 0.05,
      findings: { critical: 0, major: 0, minor: 0, suggestions: 0 },
      engine: 'v2_a57',
      route: { tier: 'T1', source: 'fallback_no_hunks', p_chunk: null, hunks: 0, cpu_ms: null, workers: 1, models: ['sol'] },
    },
    { id: 'j3', repo: 'Exowatt-Labs/feads', pr: 12, pr_title: 'Before route telemetry', status: 'posted', engine: 'v2_a57', route: null },
    { id: 'j4', repo: 'Exowatt-Labs/bingo', pr: 5, pr_title: 'The v1 days', status: 'posted', engine: 'sol_prod', route: null },
    { id: 'j5', repo: 'Exowatt-Labs/bingo', pr: 6, pr_title: 'Renovate bump', status: 'skipped', skip_reason: 'bot', engine: 'v2_a57' },
    { id: 'j6', repo: 'Exowatt-Labs/forge', pr: 9, pr_title: 'Older reviewer', status: 'posted' },
  ],
}

function journeys() {
  return screen.getByRole('list', { name: 'Recent PR journeys' })
}

function journey(title: string): HTMLElement {
  return within(journeys()).getByText(title).closest('li') as HTMLElement
}

describe('PrReviewerPage · Overview', () => {
  beforeEach(() => {
    reviewsHook.mockReturnValue(query(JOURNEYS))
    vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  })

  it('opens on Overview and keeps the tab in ?tab without stacking history', () => {
    summaryHook.mockReturnValue(query(V2))
    renderPage('/pr-reviewer')
    expect(screen.getByRole('radio', { name: 'Overview' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByRole('region', { name: 'Reviewer at a glance' })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Reviewer status' })).not.toBeInTheDocument()
    expect(screen.queryByText('How it works')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('radio', { name: 'Details' }))
    expect(screen.getByTestId('location')).toHaveTextContent('REPLACE ?tab=details')
    expect(screen.getByRole('region', { name: 'Reviewer status' })).toBeInTheDocument()
    expect(screen.getByText('How it works')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('radio', { name: 'Overview' }))
    expect(screen.getByTestId('location')).toHaveTextContent('REPLACE ?tab=overview')
    expect(screen.getByRole('region', { name: 'Reviewer at a glance' })).toBeInTheDocument()
  })

  it('keeps other query params when switching tabs and reads an unknown tab as Overview', () => {
    summaryHook.mockReturnValue(query(V2))
    renderPage('/pr-reviewer?days=7&tab=bogus')
    expect(screen.getByRole('radio', { name: 'Overview' })).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(screen.getByRole('radio', { name: 'Details' }))
    expect(screen.getByTestId('location')).toHaveTextContent('?days=7&tab=details')
  })

  it('shows the headline: status pill, real coverage without placeholder orgs, live work and budget', () => {
    summaryHook.mockReturnValue(query(V2))
    renderPage('/pr-reviewer')
    const head = screen.getByRole('region', { name: 'Reviewer at a glance' })
    expect(head).toHaveTextContent('Polling·Wingman v2')
    expect(within(head).getByRole('img', { name: 'Graft router' })).toBeInTheDocument()
    expect(within(head).getByText('3 orgs')).toBeInTheDocument()
    expect(head).toHaveTextContent('3 orgs · 133 repos')
    expect(head).not.toHaveTextContent('ExoDyne')
    expect(screen.queryByText(/app not installed|placeholder/)).not.toBeInTheDocument()
    expect(head).toHaveTextContent('1 running · 0 queued')
    expect(within(head).getByRole('meter', { name: 'Monthly budget used' })).toHaveAttribute('aria-valuenow', '412')
    expect(head).toHaveTextContent('27% of cap')
  })

  it('never shows a recovered poller error on Overview, and keeps it quiet on Details', () => {
    summaryHook.mockReturnValue(query(V2))
    renderPage('/pr-reviewer')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.queryByText(/GitHub 502/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Poller failing/)).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('radio', { name: 'Details' }))
    const note = screen.getByText(/Recovered: GitHub 502: Bad Gateway/)
    expect(note).toHaveClass('text-muted')
    expect(note).not.toHaveClass('text-fail-ink')
    expect(screen.getByText('placeholder · no app')).toBeInTheDocument()
  })

  it('shows a current poller failure on Overview', () => {
    summaryHook.mockReturnValue(query({ ...V2, poller: { ...V2.poller!, last_poll_at: AGO(3), last_error_at: AGO(1) } }))
    renderPage('/pr-reviewer')
    const alert = screen.getByRole('alert')
    expect(alert).toHaveTextContent('Poller failing')
    expect(alert).toHaveTextContent('GitHub 502: Bad Gateway')
  })

  it('treats a poller that has never polled as failing', () => {
    summaryHook.mockReturnValue(query({ ...V2, poller: { ...V2.poller!, last_poll_at: null, last_error: null, last_error_at: null } }))
    renderPage('/pr-reviewer')
    expect(screen.getByRole('alert')).toHaveTextContent('Poller has not polled yet')
  })

  it('shows the four KPIs with Graft latency, load and the Copilot saving', () => {
    summaryHook.mockReturnValue(query(V2))
    renderPage('/pr-reviewer')
    const kpis = screen.getByRole('region', { name: 'Key figures' })
    expect(kpis).toHaveTextContent('Reviews posted · 30d40')
    expect(kpis).toHaveTextContent('96 inline comments · 2.4 per review')
    expect(kpis).toHaveTextContent('$0.10 avg / review · 42% KV-cache hits')
    expect(kpis).toHaveTextContent('Est. savings vs Copilot$46.20')
    expect(kpis).toHaveTextContent('92% cheaper · $1.26/review basis')
    expect(kpis).toHaveTextContent('Graft router latencyp5025 ms')
    expect(kpis).toHaveTextContent('classify on CPU · p95 48 ms · load 413 ms')
  })

  it('draws the routing pipeline from real lane counts', () => {
    summaryHook.mockReturnValue(query(V2))
    renderPage('/pr-reviewer')
    const hero = screen.getByRole('region', { name: 'Graft routing' })
    expect(within(hero).getByText('Graft v2 L14 · active')).toBeInTheDocument()
    const lanes = within(hero).getByRole('list', { name: 'Review lanes' })
    expect(within(lanes).getAllByRole('listitem').map((l) => l.textContent)).toEqual([
      'T0Fast Lane1126%Terra-medium · low-risk diffs',
      'T1Balanced Lane819%Sol-medium · moderate diffs',
      'T2Parallel Squad2355%2–3× Sol-medium + Luna-medium · high-risk diffs',
    ])
    expect(hero).toHaveTextContent('classify p5025 ms')
    expect(hero).toHaveTextContent('session load413 ms')
    expect(hero).toHaveTextContent('hunks scored318')
    expect(hero).toHaveTextContent('35 reviews scored by Graft · 7 fallbacks to the Sol lanes')
    expect(hero).toHaveTextContent('1 reviewing now')
  })

  it('explains an empty routing breakdown and still shows the live spend split', () => {
    for (const routing of [undefined, { ...V2.routing!, classified_reviews: 0, graft_classified: 0, fallback_reviews: 0, tiers: { T0: 0, T1: 0, T2: 0 } }]) {
      summaryHook.mockReturnValue(query({ ...V2, routing }))
      const { unmount } = renderPage('/pr-reviewer')
      const hero = screen.getByRole('region', { name: 'Graft routing' })
      expect(within(hero).getByText('Per-PR routing breakdown populates as new Wingman v2 reviews complete')).toBeInTheDocument()
      expect(within(hero).getByRole('list', { name: 'Spend by model' })).toHaveTextContent('GPT-6.1 Sol$3.60')
      expect(within(hero).getByRole('list', { name: 'Review lanes' })).not.toHaveTextContent('%')
      expect(hero).toHaveTextContent('classify p50—')
      expect(screen.getByRole('region', { name: 'Key figures' })).toHaveTextContent('awaiting reviews · load 413 ms')
      unmount()
    }
  })

  it('labels the Graft fallback calmly, never as missing from the host', () => {
    summaryHook.mockReturnValue(query({ ...V2, engine: { ...V2.engine!, router_status: 'fallback_sol_lanes' } }))
    renderPage('/pr-reviewer')
    const hero = screen.getByRole('region', { name: 'Graft routing' })
    expect(within(hero).getByText('Graft fallback · Sol lanes')).toHaveClass('text-muted')
    expect(screen.getByRole('region', { name: 'Key figures' })).toHaveTextContent('Graft router latencySol lanes')
    expect(screen.queryByText(/not on host|ONNX not/)).not.toBeInTheDocument()
  })

  it('renders journeys from real routes, with honest badges when there is no route', () => {
    summaryHook.mockReturnValue(query(V2))
    renderPage('/pr-reviewer')
    const routed = journey('Route the squad lane')
    expect(routed).toHaveTextContent('24 ms · p=0.81')
    expect(routed).toHaveTextContent('T2 · Parallel Squad')
    expect(within(routed).getByText('Sol')).toBeInTheDocument()
    expect(within(routed).getByText('Luna')).toBeInTheDocument()
    expect(routed).toHaveTextContent('3 workers')
    expect(within(routed).getByRole('img', { name: '1 critical, 2 major, 3 suggestions' })).toBeInTheDocument()
    expect(routed).toHaveTextContent('11.4s')
    expect(routed).toHaveTextContent('48% cached')
    expect(routed).toHaveTextContent('$0.024')
    expect(within(routed).getByText('Route the squad lane').closest('a')).toHaveAttribute(
      'href',
      'https://github.com/exowatt-oss/cicd/pull/210#pullrequestreview-9',
    )
    expect(within(routed).getByTitle('exowatt-oss/cicd#210')).toHaveAttribute('href', 'https://github.com/exowatt-oss/cicd/pull/210')

    const fb = journey('Only lockfiles and a binary')
    expect(fb).toHaveTextContent('Sol lanes')
    expect(fb).toHaveTextContent('no scorable hunks')
    expect(fb).not.toHaveTextContent('p=')
    expect(fb).toHaveTextContent('no findings')

    const pre = journey('Before route telemetry')
    expect(pre).toHaveTextContent('Wingman v2')
    expect(pre).not.toHaveTextContent(/ms|p=|T\d/)
    expect(journey('The v1 days')).toHaveTextContent('Sol-high (v1)')
    expect(journey('Older reviewer')).not.toHaveTextContent(/Wingman|Sol|Graft/)
    // skipped PRs never reached the engine
    expect(within(journeys()).queryByText('Renovate bump')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'View all in Details' }))
    expect(screen.getByTestId('location')).toHaveTextContent('?tab=details')
    expect(screen.getByRole('region', { name: 'Reviewer status' })).toBeInTheDocument()
  })

  it('adds a route column to the Details feed when the reviewer sends routes', () => {
    summaryHook.mockReturnValue(query(V2))
    renderPage('/pr-reviewer?tab=details')
    const table = screen.getAllByRole('table')[0]
    expect(within(table).getByText('Route · kind')).toBeInTheDocument()
    expect(within(table).queryByText('Kind')).not.toBeInTheDocument()
    expect(within(table).getAllByText('Sol lanes').length).toBeGreaterThan(0)
    expect(within(table).getAllByText('Sol-high (v1)').length).toBeGreaterThan(0)
    expect(within(table).getAllByText('Squad').length).toBeGreaterThan(0)
  })
})

