import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import type { MbsSubmission, MbsTestRun } from '@/api/mbs'

import { testsProof } from '@/lib/mbs'

import { TestsPanel } from './Detail'

const run: MbsTestRun = {
  name: 'e2e',
  package: 'hypergoose',
  target: 'e2e',
  expected: 7,
  passed: 7,
  ignored: 0,
  repeat: 1,
  concurrency: 1,
  services: ['postgres'],
  testlist: 'a'.repeat(64),
  test: 'b'.repeat(64),
  spec: 'c'.repeat(64),
  testlist_proof: 't2',
  test_proof: 't2',
  names: ['j1_boot_cli_jobs_and_operator_sso', 'j2_agent_grant_rest_gateway_and_access_log_chain'],
  names_truncated: false,
}

const sub = (tests: MbsSubmission['tests'], state = 'accepted') =>
  ({
    id: 's1',
    repo: 'Exowatt-Labs/hypergoose',
    pr: 7,
    ref: null,
    head: 'aa'.repeat(20),
    signer: 'astherath',
    state,
    nodes: 760,
    hits: 700,
    frontier: 59,
    created_at: '2026-10-28T00:00:00Z',
    tree: 'bb'.repeat(20),
    base_ref: 'main',
    base_commit: 'cc'.repeat(20),
    tests,
  }) as unknown as MbsSubmission

const tests = (runs = [run]) => ({ runs, expected: 7, passed: 7, root: 'd'.repeat(64) })

describe('TestsPanel', () => {
  it('says how many required tests passed, that cicd re-ran them, and lists each run', () => {
    const { container } = render(<TestsPanel v={sub(tests())} />)
    expect(screen.getByText('7 of 7 required tests passed in 1 run')).toBeInTheDocument()
    expect(screen.getByText(/cicd re-runs each test run on its own machines \(T2\)/)).toBeInTheDocument()
    expect(screen.getByText('test:e2e')).toBeInTheDocument()
    expect(screen.getByText('7/7 passed')).toBeInTheDocument()
    expect(screen.getByText(/hypergoose · e2e · postgres · re-run on T2 · list re-listed on T2/)).toBeInTheDocument()
    expect(container.textContent).not.toMatch(/attest|signed by/i)
    fireEvent.click(screen.getByText('test:e2e'))
    expect(screen.getByRole('list', { name: 'Tests in e2e' })).toHaveTextContent('j1_boot_cli_jobs_and_operator_sso')
  })

  it('claims nothing before T2 has reproduced the tests', () => {
    render(<TestsPanel v={sub(tests(), 'verifying')} />)
    expect(screen.getByText('7 required tests in 1 run, being verified')).toBeInTheDocument()
    expect(screen.queryByText('7/7 passed')).not.toBeInTheDocument()
    render(<TestsPanel v={sub(tests(), 'rejected')} />)
    expect(screen.getByText('7 required tests in 1 run, not verified')).toBeInTheDocument()
  })

  it('names how the tests were proven', () => {
    expect(testsProof(tests())).toBe('re-run on T2')
    expect(testsProof(tests([{ ...run, test_proof: 'ledger' }]))).toBe('all ledger hits')
    expect(testsProof(tests([run, { ...run, name: 'j7', test_proof: 'ledger' }]))).toBe('1 of 2 runs re-run on T2')
  })

  it('renders nothing without a tests block', () => {
    const { container } = render(<TestsPanel v={sub(null)} />)
    expect(container).toBeEmptyDOMElement()
  })
})
