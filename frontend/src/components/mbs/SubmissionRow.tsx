import type { CSSProperties } from 'react'
import { Link } from 'react-router-dom'

import type { MbsSubmissionSummary } from '@/api/mbs'
import { RepoGlyph } from '@/components/run'
import { cn, formatRelative } from '@/lib/format'
import { ms, prUrl, refLabel, repoShortName } from '@/lib/mbs'

import { NodesBar, VerdictBadge } from './common'

/** Column header for a list of SubmissionRow (wide screens only). */
export function SubmissionHead() {
  return (
    <div
      className="hidden grid-cols-[minmax(0,1fr)_112px_150px_64px_56px] items-center gap-x-4 border-b border-border px-4 py-2 text-[12px] text-subtle md:grid"
      aria-hidden
    >
      <span>Repository and head</span>
      <span>Verdict</span>
      <span>Ledger hits / new</span>
      <span className="text-right">T2 wall</span>
      <span className="text-right">Age</span>
    </div>
  )
}

/**
 * One verification: repo + PR/ref + head on the left, verdict, the hits-vs-new proportion,
 * T2 wall time and age. The whole row opens the detail page (a stretched link); the PR number
 * opens the pull request on GitHub. On phones it folds into two lines and keeps the verdict.
 */
export function SubmissionRow({ s, now, style, className }: { s: MbsSubmissionSummary; now: number; style?: CSSProperties; className?: string }) {
  const pr = prUrl(s.repo, s.pr)
  return (
    <div
      style={style}
      className={cn(
        'group relative grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1.5 px-4 py-2.5 transition-colors duration-100 hover:bg-hover',
        'md:grid-cols-[minmax(0,1fr)_112px_150px_64px_56px] md:gap-x-4',
        className,
      )}
    >
      <span className="flex min-w-0 items-center gap-2.5">
        <RepoGlyph repo={s.repo} size="md" />
        <span className="flex min-w-0 flex-col">
          <span className="flex min-w-0 items-baseline gap-1.5 text-[13px]">
            <Link
              to={`/mbs/submissions/${encodeURIComponent(s.id)}`}
              className="truncate font-medium text-fg outline-none after:absolute after:inset-0 after:content-[''] focus-visible:after:rounded-md focus-visible:after:ring-2 focus-visible:after:ring-run/50"
            >
              {repoShortName(s.repo)}
              {!pr && <span className="tabular font-normal text-fg-2"> {refLabel(s)}</span>}
            </Link>
            {pr && (
              <a
                href={pr}
                target="_blank"
                rel="noreferrer"
                className="tabular relative z-[1] shrink-0 text-fg-2 underline-offset-2 hover:text-fg hover:underline"
                title={`Open PR #${s.pr} on GitHub`}
              >
                #{s.pr}
              </a>
            )}
          </span>
          <span className="flex min-w-0 items-center gap-2 text-[11.5px] text-muted">
            <code className="mono text-fg-2">{s.head.slice(0, 7)}</code>
            <span className="truncate">by {s.signer}</span>
          </span>
        </span>
      </span>
      <span className="justify-self-end md:justify-self-start">
        <VerdictBadge state={s.state} />
      </span>
      <span className="col-span-2 flex min-w-0 items-center justify-between gap-3 md:col-span-1 md:block">
        <NodesBar hits={s.hits} frontier={s.frontier} />
        <span className="tabular text-[11.5px] text-subtle md:hidden">
          {s.t2_wall_ms ? `T2 ${ms(s.t2_wall_ms)} · ` : ''}
          {formatRelative(s.finished_at ?? s.created_at, now)}
        </span>
      </span>
      <span className="tabular hidden text-right text-[12px] text-fg-2 md:block">{s.t2_wall_ms ? ms(s.t2_wall_ms) : <span className="text-subtle">—</span>}</span>
      <span className="tabular hidden text-right text-[11.5px] text-subtle md:block" title={s.created_at}>
        {formatRelative(s.finished_at ?? s.created_at, now).replace(' ago', '')}
      </span>
    </div>
  )
}
