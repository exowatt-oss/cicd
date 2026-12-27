import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import type { CrossReuse, TestBoxes } from '@/lib/mbsExplain'

import { GREEN, WALK_RUN } from '@/lib/mbsStory'

import { CrossRepo, KindMap, PushToGreen, RunHistory, TestsAsBoxes } from './Explain'

// hypergoose PR #66's first run on prod (submission 26b1a47f, 2026-10-28)
const CROSS: CrossReuse = {
  repo: 'hypergoose',
  from: 'bingo',
  nodes: 728,
  reused: 468,
  libCompiles: 410,
  libraries: 166,
  buildScripts: 58,
  otherReused: 0,
  rerun: 260,
  own: 3,
  checks: 12,
  libsNew: 202,
  libsOther: 35,
  buildRerun: 8,
  example: 'chrono',
}

const TESTS: TestBoxes = {
  id: 'hg',
  repo: 'hypergoose',
  pr: 68,
  expected: 14,
  passed: 14,
  rerun: 1,
  ledger: 1,
  listsLedger: 1,
  runs: [
    { name: 'all', expected: 7, passed: 7, repeat: 1, test: 't2', list: 't2', secs: 312.5 },
    { name: 'j6x20', expected: 7, passed: 7, repeat: 20, test: 'ledger', list: 'ledger', secs: null },
  ],
}

describe('How it works visuals', () => {
  it('answers how another repo verified a run’s boxes, and why that is safe', () => {
    render(<CrossRepo c={CROSS} />)
    expect(screen.getByText('468 verified by bingo')).toBeInTheDocument()
    expect(screen.getByText('compiles of 166 open‑source libraries')).toBeInTheDocument()
    expect(screen.getByText('260 re‑ran on our machines')).toBeInTheDocument()
    expect(screen.getByText('libraries bingo builds with other features, e.g. chrono')).toBeInTheDocument()
    expect(screen.getByText('its own code: compile, lint, format, proofs').previousSibling).toHaveTextContent('15')
    expect(screen.getByText(/Only identical inputs match/)).toBeInTheDocument()
    expect(screen.getByText(/own code never matches another repo’s/)).toBeInTheDocument()
  })

  it('shows tests as two boxes, with a real run’s test boxes when there is one', () => {
    const { rerender } = render(<TestsAsBoxes t={null} />)
    expect(screen.getByText('New or changed')).toBeInTheDocument()
    expect(screen.getByText('From the ledger. Not re‑run.')).toBeInTheDocument()
    expect(screen.queryByText('Measured')).toBeNull()
    rerender(<TestsAsBoxes t={TESTS} />)
    expect(screen.getByText(/hypergoose PR #68: 2 test runs, 14 tests/)).toBeInTheDocument()
    expect(screen.getByText('re‑ran in 5m 13s')).toBeInTheDocument()
    expect(screen.getByText('ledger')).toBeInTheDocument()
    expect(screen.getByText(/14\/14 passed · 1 test list from the ledger/)).toBeInTheDocument()
    expect(screen.getByText(/re‑runs alone .* native PostgreSQL/)).toBeInTheDocument()
    expect(screen.getByText(/change backend\/ and the journeys re‑run/)).toBeInTheDocument()
    // never a signature as the proof
    expect(document.body.textContent).not.toMatch(/sign/i)
  })

  it('always lists the test kinds of box', () => {
    render(<KindMap boxes={[{ kind: 'rustc', label: 'rustc', total: 1093, hit: 1093, fresh: 0, mismatch: 0, error: 0 }]} tests={TESTS} />)
    const list = screen.getByRole('list', { name: 'Kinds of box' })
    expect(within(list).getByText('testlist')).toBeInTheDocument()
    expect(within(list).getByText('test')).toBeInTheDocument()
    expect(within(list).getAllByText('in hypergoose')).toHaveLength(2)
  })

  it('groups runs by repo on shared scales', () => {
    const run = (id: string, repo: string, label: string, frontier: number) => ({ id, label, repo, nodes: 728, hits: 728 - frontier, frontier, t2Ms: 1000, ledger: 1, at: '' })
    render(
      <RunHistory
        groups={[
          { repo: 'Exowatt-Labs/bingo', runs: [run('a', 'Exowatt-Labs/bingo', 'First run · main', 1183)] },
          { repo: 'Exowatt-Labs/hypergoose', runs: [run('b', 'Exowatt-Labs/hypergoose', 'First run · PR #66', 260), run('c', 'Exowatt-Labs/hypergoose', 'PR #66 again', 9)] },
        ]}
      />,
    )
    expect(screen.getByText('hypergoose')).toHaveStyle({ gridColumn: 'span 2' })
    expect(screen.getByText('PR #66 again')).toBeInTheDocument()
    expect(screen.queryByText(/scheduling bug/)).toBeNull()
  })

  it('flags the admission-bug runs instead of showing them as normal', () => {
    const run = (id: string, label: string, t2Ms: number) => ({ id, label, repo: 'Exowatt-Labs/hypergoose', nodes: 1202, hits: 1040, frontier: 162, t2Ms, ledger: 1, at: '' })
    const { container } = render(<RunHistory runs={[run('1da673a3-ee11-429b-914c-37fdce69159a', 'PR #69', 3389980), run('a293bfb1-3d7e-4195-a01e-fa69099588ff', 'PR #69 again', 482648)]} focus={1} />)
    const flagged = [...container.querySelectorAll('.story-hist-val[data-flag]')].map((e) => e.textContent)
    expect(flagged).toEqual(['56m†'])
    expect(screen.getAllByText('8m 3s')[0]).not.toHaveAttribute('data-flag')
    expect(screen.getByText(/† PR #69 56m 30s: slowed by a T2 scheduling bug .* fixed in ci-dagger v0.10.1. Not normal./)).toBeInTheDocument()
  })

  it('compares push to green: MBS vs the GitHub Actions Rust job with e2e, both measured', () => {
    render(<PushToGreen g={GREEN[WALK_RUN]} />)
    const card = screen.getByRole('group', { name: 'Push to green: 15m 43s with MBS, 21m 36s to 24m 57s without' })
    expect(within(card).getByText('Measured')).toBeInTheDocument()
    expect(within(card).getByText(/Green 5m 53s to 9m 14s sooner/)).toBeInTheDocument()
    expect(within(card).getByRole('link', { name: '1m 49s' })).toHaveAttribute('href', expect.stringContaining('40791462010'))
    expect(within(card).getByText(/Push 1 .* left out: .* scheduling bug \(56m 30s\)/)).toBeInTheDocument()
    expect(within(card).getByText(/6.4 min of it: the e2e journeys/)).toBeInTheDocument()
  })
})
