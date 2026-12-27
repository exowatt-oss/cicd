import { Check, KeyRound, X } from 'lucide-react'

import { cn } from '@/lib/format'
import { count } from '@/lib/mbs'
import { treeLayout, type KindBox } from '@/lib/mbsStory'
import { useWidth } from '@/lib/useWidth'

/**
 * The one drawing the slides and the walkthrough share: a run's build steps as boxes (one per
 * node kind), hashed pairwise up an RFC 6962 tree into a single root, the signed token.
 *
 * `phase` walks it through the story:
 *   work     every box rebuilding (the problem)
 *   boxes    the boxes, each with its fingerprint
 *   tree     + the tree and the root
 *   signed   + the root signed (the golden token)
 *   checked  signature and tree verified; known boxes found in the ledger
 *   rerun    only the new part of each box is lit, re-running in the sandbox
 *   done     every box verified (accepted)
 *   rejected one box did not reproduce
 */
export type TreePhase = 'work' | 'boxes' | 'tree' | 'signed' | 'checked' | 'rerun' | 'done' | 'rejected'

const RANK: Record<TreePhase, number> = { work: 0, boxes: 1, tree: 2, signed: 3, checked: 4, rerun: 5, done: 6, rejected: 6 }

/** A decorative fingerprint: five bars whose heights come from the kind name (not a hash claim). */
function Fingerprint({ x, y, seed }: { x: number; y: number; seed: string }) {
  let h = 7
  for (const c of seed) h = (h * 31 + c.charCodeAt(0)) >>> 0
  return (
    <g className="story-fp" aria-hidden>
      {Array.from({ length: 6 }, (_, i) => {
        const v = 3 + ((h >>> (i * 4)) & 7)
        return <rect key={i} x={x + i * 4} y={y - v} width={2} height={v} rx={1} />
      })}
    </g>
  )
}

function Leaf({ b, x, y, w, h, phase, showCounts, i }: { b: KindBox; x: number; y: number; w: number; h: number; phase: TreePhase; showCounts: boolean; i: number }) {
  const rank = RANK[phase]
  const narrow = w < 60
  const pad = narrow ? 5 : 9
  const barW = w - pad * 2
  const total = Math.max(1, b.total)
  const fail = b.mismatch + b.error
  const fresh = b.fresh
  const freshW = fresh ? Math.max(3, (fresh / total) * barW) : 0
  const failW = fail ? Math.max(4, (fail / total) * barW) : 0
  const allKnown = fresh + fail === 0
  const state =
    phase === 'work'
      ? 'work'
      : fail && rank >= 5
        ? 'fail'
        : rank >= 6 || (rank >= 4 && allKnown)
          ? 'ok'
          : rank === 5 && !allKnown
            ? 'new'
            : 'plain'
  const midX = x + w / 2
  return (
    <g className="story-leaf" data-state={state} style={{ ['--i' as string]: i }}>
      <rect className="story-box" x={x} y={y} width={w} height={h} rx={narrow ? 6 : 9} />
      {phase === 'work' && <rect className="story-hatch" x={x + 1} y={y + 1} width={w - 2} height={h - 2} rx={narrow ? 5 : 8} />}
      <text className={cn('story-kind', narrow && 'story-kind-sm')} x={narrow ? midX : x + pad} y={y + (narrow ? 15 : 18)} textAnchor={narrow ? 'middle' : 'start'}>
        {b.label}
      </text>
      {showCounts && rank >= 1 ? (
        <text className="story-count" x={narrow ? midX : x + pad} y={y + (narrow ? 32 : 40)} textAnchor={narrow ? 'middle' : 'start'}>
          {narrow && b.total >= 1000 ? `${(b.total / 1000).toFixed(1)}k` : count(b.total)}
        </text>
      ) : rank >= 1 && rank < 4 ? (
        <Fingerprint x={narrow ? midX - 11 : x + pad} y={y + (narrow ? 34 : 42)} seed={b.kind} />
      ) : null}
      {rank >= 4 && (
        <g className="story-split" aria-hidden>
          <rect className="story-split-track" x={x + pad} y={y + h - (narrow ? 9 : 12)} width={barW} height={4} rx={2} />
          {b.hit > 0 && <rect className="story-split-hit" x={x + pad} y={y + h - (narrow ? 9 : 12)} width={barW} height={4} rx={2} />}
          {freshW > 0 && <rect className="story-split-new" x={x + pad + barW - freshW - failW} y={y + h - (narrow ? 9 : 12)} width={freshW} height={4} rx={2} />}
          {failW > 0 && <rect className="story-split-fail" x={x + pad + barW - failW} y={y + h - (narrow ? 9 : 12)} width={failW} height={4} rx={2} />}
        </g>
      )}
      {(state === 'ok' || state === 'fail') && !narrow && (
        <g className="story-leaf-mark" transform={`translate(${x + w - 18} ${y + 6})`} aria-hidden>
          <circle cx={6} cy={6} r={6.5} />
          {state === 'ok' ? <Check x={1.5} y={1.5} width={9} height={9} strokeWidth={3} /> : <X x={1.5} y={1.5} width={9} height={9} strokeWidth={3} />}
        </g>
      )}
    </g>
  )
}

export function BuildTree({
  boxes,
  phase,
  rootLabel,
  label,
  showCounts = false,
  className,
}: {
  boxes: KindBox[]
  phase: TreePhase
  rootLabel?: string | null
  label: string
  showCounts?: boolean
  className?: string
}) {
  const [ref, width] = useWidth<HTMLDivElement>(640)
  const n = Math.max(1, boxes.length)
  const L = treeLayout(n, width)
  const rank = RANK[phase]
  const showTree = rank >= 2
  const narrow = width < 480
  const tokenW = Math.min(width - 8, narrow ? 196 : 248)
  const rootText = narrow && rootLabel ? rootLabel.split(' · ')[0] : rootLabel
  const tokenState = phase === 'rejected' ? 'fail' : rank >= 6 ? 'ok' : rank >= 4 ? 'ok' : rank >= 3 ? 'signed' : 'plain'
  const edgeState = phase === 'rejected' ? 'fail' : rank >= 4 ? 'ok' : 'plain'
  const top = showTree ? 0 : L.leaves[0].y - 2
  const height = L.height - top
  return (
    <div ref={ref} className={cn('story-tree w-full min-w-0', className)} data-phase={phase}>
      <svg role="img" aria-label={label} width={width} height={height} viewBox={`0 ${top} ${width} ${height}`} className="block overflow-visible">
        {showTree && (
          <g className="story-edges" data-state={edgeState}>
            {L.edges.map((e, i) => {
              const my = (e.from.y + e.to.y) / 2
              return (
                <path
                  key={i}
                  pathLength={1}
                  className="story-edge"
                  style={{ ['--l' as string]: e.level }}
                  d={`M ${e.from.x} ${e.from.y} C ${e.from.x} ${my}, ${e.to.x} ${my}, ${e.to.x} ${e.to.y}`}
                />
              )
            })}
            {L.joins.map((j, i) => (
              <circle key={i} className="story-join" cx={j.x} cy={j.y} r={4} style={{ ['--l' as string]: 1 }} />
            ))}
          </g>
        )}
        {boxes.map((b, i) => (
          <Leaf key={b.kind} b={b} i={i} x={L.leaves[i].x} y={L.leaves[i].y} w={L.box.w} h={L.box.h} phase={phase} showCounts={showCounts} />
        ))}
        {showTree && (
          <g className="story-token" data-state={tokenState} transform={`translate(${L.root.x - tokenW / 2} ${L.root.y - 20})`}>
            <rect width={tokenW} height={40} rx={20} />
            {tokenState === 'signed' || tokenState === 'ok' || tokenState === 'fail' ? (
              <g className="story-token-icon" aria-hidden>
                <circle cx={20} cy={20} r={12} />
                {tokenState === 'fail' ? (
                  <X x={13} y={13} width={14} height={14} strokeWidth={2.5} />
                ) : tokenState === 'ok' ? (
                  <Check x={13} y={13} width={14} height={14} strokeWidth={2.5} />
                ) : (
                  <KeyRound x={13} y={13} width={14} height={14} strokeWidth={2} />
                )}
              </g>
            ) : (
              <circle className="story-token-dot" cx={20} cy={20} r={5} aria-hidden />
            )}
            <text className="story-token-label" x={40} y={17}>
              {tokenState === 'signed' ? 'golden token, signed' : tokenState === 'ok' ? 'verified' : tokenState === 'fail' ? 'rejected' : 'root'}
            </text>
            <text className="story-token-hash" x={40} y={31}>
              {rootText ?? 'one hash for the whole run'}
            </text>
          </g>
        )}
      </svg>
    </div>
  )
}
