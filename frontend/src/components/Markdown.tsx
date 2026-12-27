/**
 * A small, safe Markdown renderer for agent-written text (LMNOP run summaries).
 *
 * Builds React elements only: never HTML strings, never dangerouslySetInnerHTML, so
 * untrusted text can't inject markup. Covers what an agent summary uses: headings,
 * paragraphs, bullet / numbered lists (indent-nested), block quotes, fenced code,
 * rules, simple pipe tables, and inline `code`, **bold**, *em*, [links](https://…)
 * and bare https URLs. Links are http(s)/mailto only; anything else stays text.
 */
import type { ReactNode } from 'react'

import { cn } from '@/lib/format'
import { parseMarkdown, safeHref } from '@/lib/markdown'

// ----------------------------------------------------------------- inline

const INLINE =
  /`([^`]+)`|\[([^\]]+)\]\(([^)\s]+)(?:\s+"[^"]*")?\)|\*\*(.+?)\*\*|__(.+?)__|(?<![\w*])\*(?![\s*])(.+?)(?<![\s*])\*(?![\w*])|(?<![\w_])_(?![\s_])(.+?)(?<![\s_])_(?![\w_])|(https?:\/\/[^\s<>()]*[^\s<>().,;:!?'"`*])/g

function renderInline(text: string, keyPrefix = 'i'): ReactNode[] {
  const out: ReactNode[] = []
  let last = 0
  let n = 0
  for (const m of text.matchAll(INLINE)) {
    const at = m.index ?? 0
    if (at > last) out.push(text.slice(last, at))
    const key = `${keyPrefix}-${n++}`
    const [, code, linkText, linkHref, b1, b2, e1, e2, url] = m
    if (code != null) {
      out.push(
        <code key={key} className="mono rounded bg-selected px-1 py-px text-[0.92em] break-words text-fg">
          {code}
        </code>,
      )
    } else if (linkText != null) {
      const href = safeHref(linkHref)
      out.push(
        href ? (
          <a key={key} href={href} target="_blank" rel="noreferrer noopener" className="text-fg underline decoration-border-strong underline-offset-2 hover:decoration-fg">
            {renderInline(linkText, key)}
          </a>
        ) : (
          <span key={key}>{renderInline(linkText, key)}</span>
        ),
      )
    } else if (b1 != null || b2 != null) {
      out.push(
        <strong key={key} className="font-semibold text-fg">
          {renderInline((b1 ?? b2) as string, key)}
        </strong>,
      )
    } else if (e1 != null || e2 != null) {
      out.push(<em key={key}>{renderInline((e1 ?? e2) as string, key)}</em>)
    } else if (url != null) {
      out.push(
        <a key={key} href={url} target="_blank" rel="noreferrer noopener" className="break-all text-fg underline decoration-border-strong underline-offset-2 hover:decoration-fg">
          {url}
        </a>,
      )
    }
    last = at + m[0].length
  }
  if (last < text.length) out.push(text.slice(last))
  return out
}

// ----------------------------------------------------------------- component

const HEADING_CLS: Record<number, string> = {
  1: 'text-[15px] font-semibold tracking-[-0.01em]',
  2: 'text-[14px] font-semibold tracking-[-0.01em]',
  3: 'text-[13px] font-semibold',
}

export function Markdown({ source, className }: { source: string; className?: string }) {
  const blocks = parseMarkdown(source)
  return (
    <div className={cn('min-w-0 space-y-2.5 text-[13px] leading-[1.6] break-words text-fg-2', className)}>
      {blocks.map((b, i) => {
        const k = `b${i}`
        switch (b.type) {
          case 'heading': {
            // Summary headings sit under the panel's h2.
            const H = b.level === 1 ? 'h3' : b.level === 2 ? 'h4' : 'h5'
            return (
              <H key={k} className={cn('pt-1 text-fg first:pt-0', HEADING_CLS[b.level] ?? 'text-[12.5px] font-semibold')}>
                {renderInline(b.text, k)}
              </H>
            )
          }
          case 'paragraph':
            return (
              <p key={k} className="text-pretty">
                {renderInline(b.text, k)}
              </p>
            )
          case 'list': {
            const Tag = b.ordered ? 'ol' : 'ul'
            return (
              <Tag
                key={k}
                start={b.ordered && b.start !== 1 ? b.start : undefined}
                className={cn('space-y-1 pl-5', b.ordered ? 'list-decimal' : 'list-disc', 'marker:text-subtle')}
              >
                {b.items.map((it, j) => (
                  <li key={j} style={it.depth ? { marginLeft: `${it.depth * 1.1}rem` } : undefined} className="pl-0.5">
                    {renderInline(it.text, `${k}-${j}`)}
                  </li>
                ))}
              </Tag>
            )
          }
          case 'quote':
            return (
              <blockquote key={k} className="border-l-2 border-border-strong pl-3 text-muted">
                {renderInline(b.text, k)}
              </blockquote>
            )
          case 'code':
            return (
              <pre
                key={k}
                className="mono rounded-md bg-selected px-3 py-2 text-[12px] leading-[1.55] whitespace-pre-wrap text-fg [overflow-wrap:anywhere]"
              >
                <code>{b.text}</code>
              </pre>
            )
          case 'rule':
            return <hr key={k} className="border-border" />
          case 'table':
            return (
              <div key={k} className="min-w-0 overflow-hidden rounded-md border border-border">
                <table className="w-full table-fixed text-[12.5px]">
                  <thead>
                    <tr className="border-b border-border bg-surface-2">
                      {b.head.map((c, j) => (
                        <th key={j} className="px-2.5 py-1.5 text-left align-bottom font-medium [overflow-wrap:anywhere] text-muted">
                          {renderInline(c, `${k}-h${j}`)}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {b.rows.map((r, ri) => (
                      <tr key={ri} className="border-b border-row last:border-0">
                        {b.head.map((_, j) => (
                          <td key={j} className="px-2.5 py-1.5 align-top [overflow-wrap:anywhere]">
                            {renderInline(r[j] ?? '', `${k}-${ri}-${j}`)}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
        }
      })}
    </div>
  )
}
