import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { parseMarkdown, safeHref } from '@/lib/markdown'

import { Markdown } from './Markdown'

describe('parseMarkdown', () => {
  it('splits an agent summary into blocks', () => {
    const blocks = parseMarkdown(
      [
        '## 3 PRs',
        '',
        'Ranked the last 7 days',
        'of history.',
        '',
        '- one',
        '  - nested',
        '- two',
        '',
        '1. first',
        '2. second',
        '',
        '> note',
        '',
        '```sh',
        'uv run pytest',
        '```',
        '',
        '| a | b |',
        '|---|---|',
        '| 1 | 2 |',
        '',
        '---',
      ].join('\n'),
    )
    expect(blocks.map((b) => b.type)).toEqual(['heading', 'paragraph', 'list', 'list', 'quote', 'code', 'table', 'rule'])
    expect(blocks[1]).toEqual({ type: 'paragraph', text: 'Ranked the last 7 days of history.' })
    expect(blocks[2]).toMatchObject({ ordered: false, items: [{ text: 'one', depth: 0 }, { text: 'nested', depth: 1 }, { text: 'two', depth: 0 }] })
    expect(blocks[3]).toMatchObject({ ordered: true, start: 1 })
    expect(blocks[5]).toEqual({ type: 'code', lang: 'sh', text: 'uv run pytest' })
    expect(blocks[6]).toEqual({ type: 'table', head: ['a', 'b'], rows: [['1', '2']] })
  })

  it('only lets http(s) and mailto links through', () => {
    expect(safeHref('https://github.com/x')).toBe('https://github.com/x')
    expect(safeHref('mailto:a@b.c')).toBe('mailto:a@b.c')
    expect(safeHref('javascript:alert(1)')).toBeNull()
    expect(safeHref('data:text/html,hi')).toBeNull()
    expect(safeHref('//evil.example')).toBeNull()
  })
})

describe('<Markdown>', () => {
  it('renders inline formatting and safe links', () => {
    const { container } = render(
      <Markdown source={'Opened [bingo#88](https://github.com/Exowatt-Labs/bingo/pull/88): fix **flaky** `test_sync` see https://ci.dev.exowatt.com/repos/5'} />,
    )
    const link = screen.getByRole('link', { name: 'bingo#88' })
    expect(link).toHaveAttribute('href', 'https://github.com/Exowatt-Labs/bingo/pull/88')
    expect(link).toHaveAttribute('rel', expect.stringContaining('noopener'))
    expect(container.querySelector('strong')).toHaveTextContent('flaky')
    expect(container.querySelector('code')).toHaveTextContent('test_sync')
    expect(screen.getByRole('link', { name: 'https://ci.dev.exowatt.com/repos/5' })).toBeInTheDocument()
  })

  it('never turns untrusted text into markup', () => {
    const { container } = render(
      <Markdown source={'<img src=x onerror="alert(1)"> <script>alert(2)</script> [click](javascript:alert(3))'} />,
    )
    expect(container.querySelector('img')).toBeNull()
    expect(container.querySelector('script')).toBeNull()
    expect(container.querySelector('a')).toBeNull()
    expect(container).toHaveTextContent('<img src=x onerror="alert(1)">')
    expect(container).toHaveTextContent('click')
  })

  it('renders headings below the panel title', () => {
    render(<Markdown source={'# Run 12\n\n## Opened'} />)
    expect(screen.getByRole('heading', { level: 3, name: 'Run 12' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 4, name: 'Opened' })).toBeInTheDocument()
  })
})
