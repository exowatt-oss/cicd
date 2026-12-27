/** Block parser + link guard for components/Markdown.tsx (pure, unit-tested). */

export type MdBlock =
  | { type: 'heading'; level: number; text: string }
  | { type: 'paragraph'; text: string }
  | { type: 'list'; ordered: boolean; start: number; items: { text: string; depth: number }[] }
  | { type: 'quote'; text: string }
  | { type: 'code'; lang: string; text: string }
  | { type: 'rule' }
  | { type: 'table'; head: string[]; rows: string[][] }

const LIST_ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/
const FENCE = /^\s*(```+|~~~+)\s*([\w+-]*)\s*$/
const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/
const RULE = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/
const TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/

function splitRow(line: string): string[] {
  let s = line.trim()
  if (s.startsWith('|')) s = s.slice(1)
  if (s.endsWith('|') && !s.endsWith('\\|')) s = s.slice(0, -1)
  return s.split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, '|'))
}

export function parseMarkdown(src: string): MdBlock[] {
  const lines = src.replace(/\r\n?/g, '\n').split('\n')
  const out: MdBlock[] = []
  let i = 0
  const isBlank = (l: string | undefined) => l == null || !l.trim()
  while (i < lines.length) {
    const line = lines[i]
    if (isBlank(line)) {
      i++
      continue
    }
    const fence = line.match(FENCE)
    if (fence) {
      const close = fence[1]
      const body: string[] = []
      i++
      while (i < lines.length && !lines[i].trim().startsWith(close)) body.push(lines[i++])
      i++ // closing fence (or EOF)
      out.push({ type: 'code', lang: fence[2] ?? '', text: body.join('\n') })
      continue
    }
    const h = line.match(HEADING)
    if (h) {
      out.push({ type: 'heading', level: h[1].length, text: h[2] })
      i++
      continue
    }
    if (RULE.test(line)) {
      out.push({ type: 'rule' })
      i++
      continue
    }
    if (line.includes('|') && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1]) && lines[i + 1].includes('-')) {
      const head = splitRow(line)
      const rows: string[][] = []
      i += 2
      while (i < lines.length && !isBlank(lines[i]) && lines[i].includes('|')) rows.push(splitRow(lines[i++]))
      out.push({ type: 'table', head, rows })
      continue
    }
    if (/^\s{0,3}>/.test(line)) {
      const body: string[] = []
      while (i < lines.length && /^\s{0,3}>/.test(lines[i])) body.push(lines[i++].replace(/^\s{0,3}>\s?/, ''))
      out.push({ type: 'quote', text: body.join(' ') })
      continue
    }
    const li = line.match(LIST_ITEM)
    if (li) {
      const ordered = /\d/.test(li[2])
      const start = ordered ? parseInt(li[2], 10) : 1
      const base = li[1].length
      const items: { text: string; depth: number }[] = []
      while (i < lines.length) {
        const m = lines[i].match(LIST_ITEM)
        if (m && (/\d/.test(m[2]) === ordered || m[1].length > base)) {
          items.push({ text: m[3], depth: Math.min(3, Math.floor(Math.max(0, m[1].length - base) / 2)) })
          i++
        } else if (!isBlank(lines[i]) && /^\s{2,}\S/.test(lines[i]) && items.length) {
          // lazy continuation of the previous item
          items[items.length - 1].text += ` ${lines[i].trim()}`
          i++
        } else break
      }
      out.push({ type: 'list', ordered, start, items })
      continue
    }
    const body: string[] = [line.trim()]
    i++
    while (
      i < lines.length &&
      !isBlank(lines[i]) &&
      !FENCE.test(lines[i]) &&
      !HEADING.test(lines[i]) &&
      !LIST_ITEM.test(lines[i]) &&
      !/^\s{0,3}>/.test(lines[i]) &&
      !RULE.test(lines[i])
    ) {
      body.push(lines[i++].trim())
    }
    out.push({ type: 'paragraph', text: body.join(' ') })
  }
  return out
}

/** http(s) and mailto only; everything else (javascript:, data:, relative tricks) is refused. */
export function safeHref(href: string): string | null {
  const h = href.trim()
  return /^(https?:\/\/|mailto:)[^\s]+$/i.test(h) ? h : null
}
