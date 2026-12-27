import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { groupNodes } from '@/lib/mbs'
import { FIXTURE } from '@/lib/mbsFixtures'

import { FrontierMap } from './FrontierMap'

const b = FIXTURE.experiments.find((e) => e.id.endsWith('0b'))!
const data = FIXTURE.nodesOf(b)

describe('FrontierMap', () => {
  it('renders all 1 177 nodes in under 50 ms', () => {
    expect(data.nodes).toHaveLength(1177)
    // warm React + jsdom once; the budget is for a real mount, not module start-up
    render(<FrontierMap nodes={data.nodes.slice(0, 10)} kinds={data.kinds} />).unmount()

    const t0 = performance.now()
    const { container } = render(<FrontierMap nodes={data.nodes} kinds={data.kinds} />)
    const took = performance.now() - t0

    expect(took).toBeLessThan(50)
    // one path per (kind, class) instead of 1 177 elements
    expect(container.querySelectorAll('svg path').length).toBeLessThan(40)
    expect(screen.getByRole('group', { name: /1,177 nodes: 1,167 ledger hits, 10 new/ })).toBeInTheDocument()
  })

  it('is keyboard reachable: Tab focuses the map, arrows read nodes, Enter opens one', () => {
    const onOpen = vi.fn()
    render(<FrontierMap nodes={data.nodes} kinds={data.kinds} onOpen={onOpen} />)
    const map = screen.getByRole('group', { name: /DAG frontier map/ })
    expect(map).toHaveAttribute('tabindex', '0')

    map.focus()
    expect(map).toHaveFocus()
    fireEvent.keyDown(map, { key: 'ArrowRight' })
    // the first square is the first node of the first kind; new nodes sort ahead of ledger hits
    const first = groupNodes(data.nodes, data.kinds)[0].nodes[0]
    expect(first.st).not.toBe('hit')
    expect(screen.getByText(first.k)).toBeInTheDocument()
    expect(screen.getByText(first.name)).toBeInTheDocument()

    fireEvent.keyDown(map, { key: 'ArrowRight' })
    fireEvent.keyDown(map, { key: 'Enter' })
    expect(onOpen).toHaveBeenCalledTimes(1)
    expect(onOpen.mock.calls[0][0].kind).toBe('rustc')

    fireEvent.keyDown(map, { key: 'PageDown' })
    expect(screen.getByText(/Enter or click to look it up/)).toBeInTheDocument()
    fireEvent.keyDown(map, { key: 'Escape' })
    expect(screen.getByText(/Hover a square, or focus the map/)).toBeInTheDocument()
  })
})
