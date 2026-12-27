import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/client'
import App from '@/App'
import { demoVerify, FIXTURE, FIXTURE_SETUP_PROMPT, fixtureFetch } from '@/lib/mbsFixtures'

import { MbsLedgerPage } from './MbsLedger'
import { MbsOverviewPage } from './MbsOverview'
import { MbsReposPage } from './MbsRepos'
import { MbsSubmissionPage } from './MbsSubmission'
import { MbsSubmissionsPage } from './MbsSubmissions'

// Route the real API client through the fixture server, the way the backend's demo mode would answer.
const api = vi.hoisted(() => ({ forbidMe: false }))
vi.mock('@/api/client', async (orig) => {
  const mod = await orig<typeof import('@/api/client')>()
  return {
    ...mod,
    fetchApi: async (path: string, init: { method?: string; body?: unknown } = {}) => {
      if (!path.startsWith('/mbs/v1')) throw new mod.ApiError(404, { detail: 'not in this test' })
      const p = path.slice('/mbs/v1'.length)
      if (p === '/me/mbs' && api.forbidMe) throw new mod.ApiError(403, { detail: { error: 'forbidden', message: 'no' } })
      const demo = p.match(/^\/submissions\/demo-(\w+)$/)
      if (demo) return demoVerify(demo[1] as never)
      return fixtureFetch(p, init)
    },
  }
})
vi.mock('@/lib/auth', () => ({ useAuth: () => ({ user: { email: 'dev@exowatt.com', name: 'Dev', picture: null } }) }))
vi.mock('@/api/hooks', async (orig) => ({ ...(await orig<object>()), useOutage: () => ({ data: undefined }), logout: vi.fn() }))

const ROUTES = (
  <>
    <Route path="/mbs" element={<MbsOverviewPage />} />
    <Route path="/mbs/submissions" element={<MbsSubmissionsPage />} />
    <Route path="/mbs/submissions/:id" element={<MbsSubmissionPage />} />
    <Route path="/mbs/repos" element={<MbsReposPage />} />
    <Route path="/mbs/ledger" element={<MbsLedgerPage />} />
  </>
)

function renderAt(path: string, shell = false): ReturnType<typeof render> {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, refetchInterval: false } } })
  const wrap = (children: ReactNode) => (
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>{children}</MemoryRouter>
    </QueryClientProvider>
  )
  return render(wrap(<Routes>{shell ? <Route element={<App />}>{ROUTES}</Route> : ROUTES}</Routes>))
}

const id = (suffix: string) => FIXTURE.experiments.find((e) => e.id.endsWith(suffix))!.id

beforeEach(() => {
  api.forbidMe = false
  // jsdom lacks Element.scrollTo, which the app shell calls on navigation
  if (!Element.prototype.scrollTo) Element.prototype.scrollTo = () => {}
})
afterEach(() => {
  vi.restoreAllMocks()
})

describe('MBS navigation', () => {
  it('shows MBS in the sidebar right after Repositories', async () => {
    renderAt('/mbs', true)
    const nav = (await screen.findAllByRole('navigation'))[0]
    const labels = within(nav)
      .getAllByRole('link')
      .map((a) => a.textContent?.trim())
    const repos = labels.indexOf('Repositories')
    expect(repos).toBeGreaterThanOrEqual(0)
    expect(labels[repos + 1]).toBe('MBS')
    expect(within(nav).getByRole('link', { name: 'MBS' })).toHaveAttribute('href', '/mbs')
  })
})

describe('MBS pages render with fixture data', () => {
  it('/mbs: strip, stat chips, recent verifications, Try it, Get started, keys, repos — and the demo badge', async () => {
    renderAt('/mbs')
    expect(await screen.findByText('Merkle Build Service')).toBeInTheDocument()
    expect(await screen.findByRole('region', { name: 'How MBS works' })).toBeInTheDocument()
    expect(await screen.findByLabelText('MBS at a glance', undefined, { timeout: 4000 })).toHaveTextContent('1,239')
    expect(screen.getByText('Recent verifications')).toBeInTheDocument()
    expect(screen.getByText('Try it')).toBeInTheDocument()
    expect(screen.getByText('Get started')).toBeInTheDocument()
    expect(await screen.findByText('devbox-farce')).toBeInTheDocument()
    expect(await screen.findByText('Opted-in repositories')).toBeInTheDocument()
    // overview.demo === true → subtle "Sample data" badge in the page bar
    expect(await screen.findByText('Sample data')).toBeInTheDocument()
  })

  it('/mbs: Get started ticks the real steps and hides the agent prompt until asked', async () => {
    renderAt('/mbs')
    expect(await screen.findByLabelText('5 of 5 steps done')).toBeInTheDocument()
    expect(screen.getByText('All set')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Steps/ }))
    expect(screen.getByText('First accepted')).toBeInTheDocument()
    expect(screen.queryByLabelText('Agent setup prompt')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Show prompt/ }))
    expect(await screen.findByLabelText('Agent setup prompt')).toHaveTextContent('use-mbs')
  })

  it('/mbs: "Copy prompt" copies the exact setup_prompt', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    renderAt('/mbs')
    const btn = await screen.findByRole('button', { name: /Copy prompt/ })
    await waitFor(() => expect(btn).toBeEnabled())
    await act(async () => fireEvent.click(btn))
    expect(writeText).toHaveBeenCalledTimes(1)
    expect(writeText).toHaveBeenCalledWith(FIXTURE_SETUP_PROMPT)
    expect(writeText.mock.calls[0][0]).toBe(FIXTURE.skill.setup_prompt)
    expect(await screen.findByText('Copied ✓')).toBeInTheDocument()
  })

  it('/mbs: Try it replays a tampered build and stops at the tier that rejects it', async () => {
    const mm = window.matchMedia
    // reduced motion: the replay jumps straight to the verdict
    window.matchMedia = ((q: string) => ({ ...mm(q), matches: q.includes('reduce') })) as typeof window.matchMedia
    try {
      renderAt('/mbs')
      fireEvent.click(await screen.findByRole('button', { name: /Run demo/ }))
      expect(await screen.findByText('Rejected at T2', undefined, { timeout: 4000 })).toBeInTheDocument()
      expect(screen.getByRole('list', { name: 'Demo verification, step by step' })).toBeInTheDocument()
      fireEvent.change(screen.getByLabelText('Scenario'), { target: { value: 'none' } })
      fireEvent.click(screen.getByRole('button', { name: /Run demo/ }))
      expect(await screen.findByText(/Every tier passed/, undefined, { timeout: 4000 })).toBeInTheDocument()
    } finally {
      window.matchMedia = mm
    }
  })

  it('/mbs/submissions: lists verifications and filters by verdict', async () => {
    renderAt('/mbs/submissions')
    expect(await screen.findByText('#57')).toBeInTheDocument()
    expect(screen.getByText('#57').closest('a')).toHaveAttribute('href', 'https://github.com/Exowatt-Labs/bingo/pull/57')
    const rows = () => screen.getAllByRole('link').filter((a) => a.getAttribute('href')?.startsWith('/mbs/submissions/'))
    // signed in as @astherath: "Mine" is the default
    expect(screen.getByRole('radio', { name: 'Mine (@astherath)' })).toBeChecked()
    await waitFor(() => expect(rows()).toHaveLength(FIXTURE.experiments.filter((e) => e.signer === 'astherath').length))
    fireEvent.click(screen.getByRole('radio', { name: 'Everyone' }))
    await waitFor(() => expect(rows()).toHaveLength(FIXTURE.experiments.length))
    fireEvent.click(screen.getByRole('radio', { name: 'Rejected' }))
    await waitFor(() => expect(rows()).toHaveLength(3))
  })

  it('/mbs/submissions/:id: tier timeline, frontier map, slowest nodes, release and inclusion', async () => {
    renderAt(`/mbs/submissions/${id('0b')}`)
    expect(await screen.findByText('Tier timeline')).toBeInTheDocument()
    expect(screen.getByText(/Accepted in .*10 new nodes re-run, 1,167 from the ledger/)).toBeInTheDocument()
    expect(await screen.findByRole('group', { name: /DAG frontier map/ })).toBeInTheDocument()
    expect(screen.getByText('Slowest T2 nodes')).toBeInTheDocument()
    expect(screen.getByText('Deploys pull this binary')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Verify inclusion/ }))
    expect(await screen.findByText(/10 nodes proven in the ledger/, undefined, { timeout: 4000 })).toBeInTheDocument()
  })

  it('/mbs/submissions/:id: rejected verification shows the reject panel', async () => {
    renderAt(`/mbs/submissions/${id('f1')}`)
    const panel = await screen.findByRole('region', { name: 'Why it was rejected' })
    expect(panel).toHaveTextContent('t2_mismatch')
    expect(panel).toHaveTextContent('A node did not reproduce')
    expect(panel).toHaveTextContent('rustc:bingo:opt-level=3')
    expect(panel).toHaveTextContent('libbingo-e792fa23282ef73d.rlib')
    expect(within(panel).getByText('mbs run --clean && mbs submit --pr 61')).toBeInTheDocument()
    expect(screen.getByText('Rejected nodes never join the ledger.')).toBeInTheDocument()
  })

  it('/mbs/submissions/:id: an in-flight verification shows live stage and T2 progress', async () => {
    const live = FIXTURE.experiments.find((e) => e.state === 'verifying')!
    renderAt(`/mbs/submissions/${live.id}`)
    expect(await screen.findByRole('region', { name: 'Progress' })).toBeInTheDocument()
    expect(await screen.findByRole('progressbar', { name: 'T2 time against the estimate' })).toBeInTheDocument()
    expect(screen.getByText(/^≈ .+ left$/)).toBeInTheDocument()
    expect(screen.getByRole('list', { name: 'Stages' })).toHaveTextContent('T0a')
  })

  it('/mbs/submissions/:id: a demo verification carries the demo badge', async () => {
    renderAt('/mbs/submissions/demo-forged_output')
    expect(await screen.findByText('Sample data')).toBeInTheDocument()
  })

  it('/mbs/repos: admins can toggle; others see disabled switches and why', async () => {
    renderAt('/mbs/repos')
    const sw = await screen.findByRole('switch', { name: 'MBS enabled for Exowatt-Labs/bingo' })
    await waitFor(() => expect(sw).toBeEnabled())
    expect(screen.getByLabelText(/Opt in another repository/)).toBeInTheDocument()
  })

  it('/mbs/repos: non-admin (403 from /me/mbs) gets read-only switches', async () => {
    api.forbidMe = true
    renderAt('/mbs/repos')
    expect(await screen.findByText(/only cicd admins can change it/)).toBeInTheDocument()
    for (const s of await screen.findAllByRole('switch')) {
      expect(s).toBeDisabled()
      expect(s).toHaveAttribute('title', 'Only cicd admins can change opt-in')
    }
    expect(screen.queryByLabelText(/Opt in another repository/)).not.toBeInTheDocument()
  })

  it('/mbs/ledger: size, tree heads, leaves, and a key lookup with inclusion proof', async () => {
    const leaf = FIXTURE.leaves[1200]
    renderAt(`/mbs/ledger?key=${leaf.key.slice(0, 12)}`)
    expect(await screen.findByText('Signed tree heads')).toBeInTheDocument()
    expect(await screen.findByText(/Leaves #1,200–#1,238 of 1,239/)).toBeInTheDocument()
    expect(await screen.findByText(leaf.key)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Verify inclusion at the current head/ }))
    expect(await screen.findByText(/Proven: root .* at size 1,239/, undefined, { timeout: 4000 })).toBeInTheDocument()
  })

  it('/mbs: an MBS-less server shows a calm "not available yet" state', async () => {
    const client = await import('@/api/client')
    vi.spyOn(client, 'fetchApi').mockRejectedValue(new ApiError(404, { detail: 'Not Found' }))
    renderAt('/mbs')
    expect(await screen.findByText('MBS is not available yet')).toBeInTheDocument()
  })
})
