import { useMemo, useState, type KeyboardEvent, type PointerEvent } from 'react'

import './mbs.css'

import type { MbsNode } from '@/api/mbs'
import { cn } from '@/lib/format'
import { count, groupNodes, nodeClass, totals, type KindGroup } from '@/lib/mbs'
import { useWidth } from '@/lib/useWidth'

type Cls = 'hit' | 'new' | 'pending' | 'mismatch' | 'error'

function classOf(n: MbsNode): Cls {
  if (n.st === 'frontier') return 'pending'
  return nodeClass(n.st)
}

const LABEL: Record<Cls, string> = {
  hit: 'Ledger hit',
  new: 'New, re-run and matched',
  pending: 'New, waiting for T2',
  mismatch: 'Mismatch',
  error: 'Error',
}

interface Layout {
  groups: (KindGroup & { y: number; rows: number; paths: Record<Cls, string>; marks: string })[]
  cols: number
  pitch: number
  cell: number
  labelW: number
  top: number
  height: number
  flat: { g: number; i: number }[]
}

const GAP = 2

function layoutMap(nodes: MbsNode[], kinds: string[] | undefined, width: number): Layout {
  const narrow = width < 640
  const cell = narrow ? 8 : 9
  const pitch = cell + GAP
  const labelW = narrow ? 0 : 132
  const top = narrow ? 18 : 0 // label line above each group when narrow
  const cols = Math.max(8, Math.floor((width - labelW + GAP) / pitch))
  const groups: Layout['groups'] = []
  const flat: Layout['flat'] = []
  let y = 0
  groupNodes(nodes, kinds).forEach((g, gi) => {
    const rows = Math.ceil(g.nodes.length / cols)
    const gy = y + top
    const parts: Record<Cls, string[]> = { hit: [], new: [], pending: [], mismatch: [], error: [] }
    const marks: string[] = []
    g.nodes.forEach((n, i) => {
      const c = classOf(n)
      const x = labelW + (i % cols) * pitch
      const yy = gy + Math.floor(i / cols) * pitch
      if (c === 'hit') {
        const inset = narrow ? 1.5 : 2
        const s = cell - inset * 2
        parts.hit.push(`M${x + inset} ${yy + inset}h${s}v${s}h${-s}z`)
      } else {
        parts[c].push(`M${x} ${yy}h${cell}v${cell}h${-cell}z`)
        if (c === 'mismatch') marks.push(`M${x + 2.5} ${yy + 2.5}l${cell - 5} ${cell - 5}M${x + cell - 2.5} ${yy + 2.5}l${-(cell - 5)} ${cell - 5}`)
        if (c === 'error') marks.push(`M${x + 2.5} ${yy + cell / 2}h${cell - 5}`)
      }
      flat.push({ g: gi, i })
    })
    groups.push({
      ...g,
      y: gy,
      rows,
      paths: Object.fromEntries(Object.entries(parts).map(([k, v]) => [k, v.join('')])) as Record<Cls, string>,
      marks: marks.join(''),
    })
    y = gy + rows * pitch + (narrow ? 10 : 12)
  })
  return { groups, cols, pitch, cell, labelW, top, height: Math.max(0, y - (narrow ? 10 : 12)), flat }
}

/**
 * The DAG frontier map: one square per node, grouped by kind. Ledger hits are small and quiet;
 * nodes MBS had never seen are full squares in the info hue; a mismatch is red with a cross, an
 * error amber with a bar (shape + colour). Hover, or focus and use the arrow keys, to read a node.
 * Drawn as a few SVG paths per kind, so 1 177 nodes cost a handful of DOM nodes.
 */
export function FrontierMap({
  nodes,
  kinds,
  onOpen,
  className,
}: {
  nodes: MbsNode[]
  kinds?: string[]
  /** Called with the node when Enter is pressed or a square is clicked. */
  onOpen?: (n: MbsNode) => void
  className?: string
}) {
  const [ref, width] = useWidth<HTMLDivElement>(960)
  const L = useMemo(() => layoutMap(nodes, kinds, width), [nodes, kinds, width])
  const [cur, setCur] = useState<number | null>(null)
  const t = useMemo(() => totals(L.groups), [L])
  const pending = useMemo(() => nodes.filter((n) => n.st === 'frontier').length, [nodes])

  const at = (k: number | null) => (k == null || !L.flat[k] ? null : L.flat[k])
  const node = (k: number | null) => {
    const p = at(k)
    return p ? L.groups[p.g].nodes[p.i] : null
  }
  const indexOf = (g: number, i: number) => {
    let k = 0
    for (let j = 0; j < g; j++) k += L.groups[j].nodes.length
    return k + i
  }

  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (!L.flat.length) return
    const p = at(cur)
    let next: number | null = cur
    if (cur == null || !p) {
      if (['ArrowRight', 'ArrowDown', 'ArrowLeft', 'ArrowUp', 'Home'].includes(e.key)) next = 0
      else if (e.key === 'End') next = L.flat.length - 1
    } else {
      const len = L.groups[p.g].nodes.length
      switch (e.key) {
        case 'ArrowRight':
          next = Math.min(L.flat.length - 1, cur + 1)
          break
        case 'ArrowLeft':
          next = Math.max(0, cur - 1)
          break
        case 'ArrowDown':
          if (p.i + L.cols < len) next = cur + L.cols
          else if (p.g < L.groups.length - 1) next = indexOf(p.g + 1, Math.min(p.i % L.cols, L.groups[p.g + 1].nodes.length - 1))
          break
        case 'ArrowUp':
          if (p.i - L.cols >= 0) next = cur - L.cols
          else if (p.g > 0) {
            const prev = L.groups[p.g - 1].nodes.length
            const lastRow = Math.floor((prev - 1) / L.cols) * L.cols
            next = indexOf(p.g - 1, Math.min(lastRow + (p.i % L.cols), prev - 1))
          }
          break
        case 'PageDown':
          next = p.g < L.groups.length - 1 ? indexOf(p.g + 1, 0) : cur
          break
        case 'PageUp':
          next = p.g > 0 ? indexOf(p.g - 1, 0) : indexOf(0, 0)
          break
        case 'Home':
          next = indexOf(p.g, 0)
          break
        case 'End':
          next = indexOf(p.g, len - 1)
          break
        case 'Enter': {
          const n = node(cur)
          if (n && onOpen) onOpen(n)
          break
        }
        case 'Escape':
          next = null
          break
        default:
          return
      }
    }
    e.preventDefault()
    setCur(next)
  }

  const hitTest = (e: PointerEvent<SVGSVGElement>): number | null => {
    const r = e.currentTarget.getBoundingClientRect()
    const x = e.clientX - r.left - L.labelW
    const y = e.clientY - r.top
    if (x < 0) return null
    const col = Math.floor(x / L.pitch)
    if (col >= L.cols || x - col * L.pitch > L.cell) return null
    for (let g = 0; g < L.groups.length; g++) {
      const G = L.groups[g]
      const dy = y - G.y
      if (dy < 0 || dy >= G.rows * L.pitch) continue
      const row = Math.floor(dy / L.pitch)
      if (dy - row * L.pitch > L.cell) return null
      const i = row * L.cols + col
      return i < G.nodes.length ? indexOf(g, i) : null
    }
    return null
  }

  const n = node(cur)
  const p = at(cur)
  const cx = p ? L.labelW + (p.i % L.cols) * L.pitch : 0
  const cy = p ? L.groups[p.g].y + Math.floor(p.i / L.cols) * L.pitch : 0
  const summary = `${count(nodes.length)} nodes: ${count(t.hit)} ledger hits, ${count(t.new)} new${t.mismatch ? `, ${t.mismatch} mismatched` : ''}${t.error ? `, ${t.error} errored` : ''}`

  return (
    <div className={cn('min-w-0', className)}>
      <MapLegend counts={{ hit: t.hit, new: t.new - pending, pending, mismatch: t.mismatch, error: t.error }} />
      <div
        className="mt-2 mb-2 flex min-h-5 min-w-0 flex-wrap items-baseline gap-x-3 gap-y-0.5 text-[12px] text-muted"
        aria-live="polite"
        aria-atomic="true"
      >
        {n ? (
          <>
            <span className="mono min-w-0 truncate font-medium text-fg">{n.name}</span>
            <span className="mono text-fg-2">{n.k}</span>
            <span>{LABEL[classOf(n)]}</span>
            {n.secs != null && <span className="tabular text-fg-2">{n.secs < 1 ? `${Math.round(n.secs * 1000)} ms` : `${n.secs.toFixed(1)} s`}</span>}
            {onOpen && <span className="text-subtle">Enter or click to look it up</span>}
          </>
        ) : (
          <span>Hover a square, or focus the map and use the arrow keys, to read a node.</span>
        )}
      </div>
      <div
        ref={ref}
        className="mbs-waffle min-w-0"
        tabIndex={0}
        role="group"
        aria-roledescription="node map"
        aria-label={`DAG frontier map. ${summary}. Use the arrow keys to move between nodes, Page Up and Page Down to jump between kinds.`}
        onKeyDown={onKey}
        onBlur={() => setCur(null)}
      >
        <svg
          width={width}
          height={L.height}
          viewBox={`0 0 ${width} ${L.height}`}
          className="block max-w-full"
          role="img"
          aria-label={summary}
          onPointerMove={(e) => setCur(hitTest(e))}
          onPointerLeave={() => setCur(null)}
          onClick={(e) => {
            const k = hitTest(e as unknown as PointerEvent<SVGSVGElement>)
            const nd = node(k)
            if (nd && onOpen) onOpen(nd)
          }}
          style={{ cursor: onOpen ? 'pointer' : undefined }}
        >
          {L.groups.map((g) => (
            <g key={g.kind}>
              <text
                x={0}
                y={L.labelW ? g.y + L.cell - 0.5 : g.y - 6}
                className="fill-fg text-[12px] font-medium"
              >
                {g.kind}
                <tspan className="fill-muted font-normal" dx={6}>
                  {count(g.nodes.length)}
                </tspan>
                {g.counts.new + g.counts.mismatch + g.counts.error > 0 && (
                  <tspan className="fill-run-ink font-normal" dx={6}>
                    {`${count(g.counts.new + g.counts.mismatch + g.counts.error)} new`}
                  </tspan>
                )}
              </text>
              {(['hit', 'new', 'pending', 'error', 'mismatch'] as Cls[]).map((c) => (g.paths[c] ? <path key={c} d={g.paths[c]} className={c} /> : null))}
              {g.marks && <path d={g.marks} className="mark" fill="none" />}
            </g>
          ))}
          {p && <rect x={cx - 1.5} y={cy - 1.5} width={L.cell + 3} height={L.cell + 3} rx={2} className="cursor" />}
        </svg>
      </div>
    </div>
  )
}

export function MapLegend({ counts, className }: { counts: Record<Cls, number>; className?: string }) {
  const keys: Cls[] = ['hit', 'new', 'pending', 'mismatch', 'error']
  return (
    <div className={cn('flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px] text-muted', className)}>
      {keys
        .filter((k) => k === 'hit' || k === 'new' || counts[k] > 0)
        .map((k) => (
          <span key={k} className="inline-flex items-center gap-1.5">
            <span className="mbs-swatch" data-k={k} aria-hidden />
            {LABEL[k]}
            <span className="tabular font-medium text-fg">{count(counts[k])}</span>
          </span>
        ))}
    </div>
  )
}
