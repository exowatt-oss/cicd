import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import { FIXTURE, fixtureFetch } from '@/lib/mbsFixtures'

import { MbsHowItWorksPage } from './MbsHowItWorks'

// The real API client answers from the fixture server (the pilot runs are not in it, so the page
// falls back to the latest accepted PR, as it would on a fresh install).
vi.mock('@/api/client', async (orig) => {
  const mod = await orig<typeof import('@/api/client')>()
  return {
    ...mod,
    fetchApi: async (path: string, init: { method?: string; body?: unknown } = {}) => {
      if (!path.startsWith('/mbs/v1')) throw new mod.ApiError(404, { detail: 'not in this test' })
      return fixtureFetch(path.slice('/mbs/v1'.length), init)
    },
  }
})
vi.mock('@/lib/auth', () => ({ useAuth: () => ({ user: { email: 'dev@exowatt.com', name: 'Dev', picture: null } }) }))

function renderAt(path: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, refetchInterval: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/mbs/how-it-works" element={<MbsHowItWorksPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const id = (suffix: string) => FIXTURE.experiments.find((e) => e.id.endsWith(suffix))!.id

describe('MBS → How it works', () => {
  it('walks the slides with the arrow keys, the buttons, the chapters and the dots', async () => {
    renderAt('/mbs/how-it-works')
    const deck = screen.getByRole('region', { name: 'Slides: how MBS works' })
    const h3 = () => within(deck).getByRole('heading', { level: 3 })
    expect(h3()).toHaveTextContent(/Every PR re.runs every check/)
    expect(within(deck).getByRole('button', { name: 'Previous slide' })).toBeDisabled()

    fireEvent.keyDown(window, { key: 'ArrowRight' })
    expect(h3()).toHaveTextContent(/On shared CI, the work waits too/)
    expect(within(deck).getByText('Slide 2 of 27: Shared CI')).toBeInTheDocument()

    fireEvent.click(within(deck).getByRole('button', { name: 'Next slide' }))
    expect(h3()).toHaveTextContent(/built three times/)
    fireEvent.keyDown(window, { key: 'ArrowLeft' })
    expect(h3()).toHaveTextContent(/shared CI/)

    // chapters jump to their first slide
    fireEvent.click(within(deck).getByRole('button', { name: 'The tree: go to its first slide' }))
    expect(h3()).toHaveTextContent(/Two hashes combine into one/)
    expect(within(deck).getByRole('img', { name: /Two box hashes combine/ })).toBeInTheDocument()
    fireEvent.click(within(deck).getByRole('button', { name: 'A box: go to its first slide' }))
    expect(h3()).toHaveTextContent(/Each one is a box/)
    // the zoom-in reads a real ledger box
    fireEvent.keyDown(window, { key: 'ArrowRight' })
    expect(await within(deck).findByText('rustc:bingo_core')).toBeInTheDocument()
    expect(within(deck).getByText(/23 environment variables/)).toBeInTheDocument()

    fireEvent.click(within(deck).getByRole('button', { name: '27. Per week' }))
    expect(within(deck).getByRole('button', { name: '27. Per week' })).toHaveAttribute('aria-current', 'step')
    expect(within(deck).getByRole('button', { name: 'Next slide' })).toBeDisabled()
    // the one projection is labelled and shows its formula
    expect(await within(deck).findByText(/deploys ÷ 3.6 days × 7/)).toBeInTheDocument()
    expect(within(deck).getAllByText('Estimated')).not.toHaveLength(0)

    fireEvent.click(within(deck).getByRole('button', { name: '25. Three numbers' }))
    expect(h3()).toHaveTextContent(/Without MBS: .* from scratch, .* on warm Roadrunner. With MBS: /)
    expect(within(deck).getAllByText('Measured')).not.toHaveLength(0)
    expect(within(deck).getByText(/Warm Roadrunner is already a best case/)).toBeInTheDocument()

    fireEvent.click(within(deck).getByRole('button', { name: '26. Wait time' }))
    expect(h3()).toHaveTextContent(/less waiting/)
  })

  it('never presents a signature as the proof, on any slide', async () => {
    renderAt('/mbs/how-it-works')
    const deck = screen.getByRole('region', { name: 'Slides: how MBS works' })
    const seen: string[] = []
    for (let i = 0; i < 27; i++) {
      seen.push(deck.textContent ?? '')
      fireEvent.keyDown(window, { key: 'ArrowRight' })
    }
    const all = seen.join(' ')
    expect(all).toMatch(/says who submitted/)
    expect(all).not.toMatch(/signed (claim|test|result)|accepted on (a|the|your) signature|signature (covers|proves)|attest/i)
  })

  it('opens a linked slide and explains a word in place', async () => {
    renderAt('/mbs/how-it-works?slide=root')
    const deck = screen.getByRole('region', { name: 'Slides: how MBS works' })
    expect(within(deck).getByRole('heading', { level: 3 })).toHaveTextContent(/boxes become one root/)
    const term = within(deck).getByRole('button', { name: 'root: what is this?' })
    expect(term).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(term)
    expect(term).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('dialog', { name: 'Root' })).toHaveTextContent(/stands for every box below it/)
    // the deck stays where it was; Escape closes the card
    expect(within(deck).getByRole('heading', { level: 3 })).toHaveTextContent(/boxes become one root/)
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('dialog', { name: 'Root' })).toBeNull()
    // the glossary under the deck covers every word
    fireEvent.click(screen.getByRole('button', { name: 'Frontier: what is this?' }))
    expect(screen.getByRole('dialog', { name: 'Frontier' })).toHaveTextContent(/never seen/)
    fireEvent.pointerDown(document.body)
    expect(screen.queryByRole('dialog', { name: 'Frontier' })).toBeNull()
  })

  it('walks a real run step by step and keeps the keys on the deck in use', async () => {
    renderAt('/mbs/how-it-works')
    const walk = await screen.findByRole('region', { name: 'Steps of a real run' })
    expect(within(walk).getByRole('heading', { level: 3 })).toHaveTextContent(/recorded .* build steps of bingo/)
    fireEvent.pointerDown(walk)
    fireEvent.keyDown(window, { key: 'ArrowRight' })
    expect(within(walk).getByRole('heading', { level: 3 })).toHaveTextContent(/signed with astherath/)
    // the explainer deck did not move
    expect(within(screen.getByRole('region', { name: 'Slides: how MBS works' })).getByText('Slide 1 of 27: Redo')).toBeInTheDocument()
    fireEvent.click(within(walk).getByRole('button', { name: '4. Re‑ran' }))
    await waitFor(() => expect(within(walk).getByRole('list', { name: 'Re-run nodes' })).toHaveTextContent('rustc:bingo:opt-level=3'))
  })

  it('shows where a rejected run stopped and that nothing shipped', async () => {
    renderAt(`/mbs/how-it-works?run=${id('f1')}`)
    const walk = await screen.findByRole('region', { name: 'Steps of a real run' })
    await waitFor(() => expect(within(walk).getByRole('heading', { level: 3 })).toHaveTextContent(/recorded/))
    fireEvent.click(within(walk).getByRole('button', { name: '4. Re‑ran' }))
    await waitFor(() => expect(within(walk).getByRole('heading', { level: 3 })).toHaveTextContent('rustc:bingo:opt-level=3 did not reproduce.'))
    fireEvent.click(within(walk).getByRole('button', { name: '5. Verdict' }))
    expect(within(walk).getByRole('heading', { level: 3 })).toHaveTextContent(/Rejected: A node did not reproduce/)
    fireEvent.click(within(walk).getByRole('button', { name: '7. Time saved' }))
    expect(within(walk).getByRole('heading', { level: 3 })).toHaveTextContent(/Nothing shipped/)
  })
})
