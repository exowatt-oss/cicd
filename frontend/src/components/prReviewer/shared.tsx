/** Small pieces the PR Reviewer tabs share. */
import type { ReactNode } from 'react'

import { cn } from '@/lib/format'
import { repoName } from '@/lib/prReviewer'
import { TONES } from '@/lib/status'

export const REVIEWER_REPO = 'https://github.com/exowatt-oss/gh-pr-reviewer'
export const REVIEWER_DOCS = 'https://gh-pr-reviewer.docs.exowatt.com/'
export const REVIEWER_APP = 'https://gh-pr-reviewer.apps.exowatt.com/'

export const TH = 'px-3 py-2 text-left text-[12px] font-normal text-muted'

/** Status as icon + label in the tone's text colour; never a tinted box. */
export function ToneLabel({ tone, label, className }: { tone: keyof typeof TONES; label: ReactNode; className?: string }) {
  const t = TONES[tone]
  const Icon = t.icon
  return (
    <span className={cn('inline-flex items-center gap-1.5 text-[12.5px] font-medium whitespace-nowrap', t.ink, className)}>
      <Icon className={cn('h-3.5 w-3.5 shrink-0', t.mark, t.spin && 'spin')} aria-hidden />
      {label}
    </span>
  )
}

/** "cicd #41": a long repo name truncates, the PR number always shows. */
export function PrRef({ repo, pr }: { repo: string; pr: number }) {
  return (
    <span className="flex min-w-0 items-baseline gap-1">
      <span className="truncate">{repoName(repo)}</span>
      <span className="tabular shrink-0 font-normal text-muted">#{pr}</span>
    </span>
  )
}

/** A neutral model chip ("Sol", "Luna"). */
export function ModelChip({ children, title }: { children: ReactNode; title?: string }) {
  return (
    <span
      title={title}
      className="inline-flex h-[18px] items-center rounded-[4px] bg-selected px-1.5 text-[11px] font-medium whitespace-nowrap text-fg-2"
    >
      {children}
    </span>
  )
}

/** Inline code; short tokens never break mid-way, a long path may (`wrap`). */
export function Code({ children, wrap = false }: { children: ReactNode; wrap?: boolean }) {
  return (
    <code className={cn('mono rounded bg-selected px-1 py-px text-[12px] text-fg', wrap ? 'break-words' : 'whitespace-nowrap')}>
      {children}
    </code>
  )
}

export function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <h3 className="mb-1 text-[12px] font-medium text-muted">{title}</h3>
      <div className="min-w-0">{children}</div>
    </div>
  )
}
