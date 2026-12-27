import type { ReactNode } from 'react'
import { NavLink } from 'react-router-dom'
import { Check, Copy, FlaskConical, TriangleAlert } from 'lucide-react'

import './mbs.css'

import { ApiError } from '@/api/client'
import { PageBody, PageHeader, Panel, UpstreamNotice, type Crumb } from '@/components/ui'
import { cn } from '@/lib/format'
import { count, hex12, stateInfo } from '@/lib/mbs'
import { useCopy } from '@/lib/mbsHooks'
import { TONES, type Tone } from '@/lib/status'

/** Verdict chip: icon + label in the state's tone (same look as StatusBadge). */
export function VerdictBadge({ state, className, subtle = false }: { state: string; className?: string; subtle?: boolean }) {
  const { tone, label } = stateInfo(state)
  return <ToneBadge tone={tone} label={label} className={className} subtle={subtle} />
}

export function ToneBadge({ tone, label, className, subtle = false }: { tone: Tone; label: ReactNode; className?: string; subtle?: boolean }) {
  const t = TONES[tone]
  const Icon = t.icon
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 text-[12px] font-medium whitespace-nowrap',
        !subtle && 'h-[22px] rounded-full pr-2.5 pl-1.5',
        !subtle && t.chip,
        t.ink,
        className,
      )}
    >
      <Icon className={cn('h-3.5 w-3.5 shrink-0', t.mark, t.spin && 'spin')} strokeWidth={2} aria-hidden />
      {label}
    </span>
  )
}

/** Copy button with "Copied ✓" feedback announced to screen readers. */
export function CopyButton({
  text,
  label = 'Copy',
  done = 'Copied',
  className,
  variant = 'default',
  iconOnly = false,
  title,
}: {
  text: string | null | undefined
  label?: string
  done?: string
  className?: string
  variant?: 'default' | 'primary' | 'ghost' | 'onDark'
  iconOnly?: boolean
  title?: string
}) {
  const [state, copy] = useCopy()
  const Icon = state === 'ok' ? Check : Copy
  return (
    <button
      type="button"
      disabled={!text}
      onClick={() => text && void copy(text)}
      title={title ?? label}
      aria-label={iconOnly ? (title ?? label) : undefined}
      className={cn(
        'inline-flex h-7 shrink-0 items-center gap-1.5 rounded-md text-[12px] font-medium whitespace-nowrap transition-[background-color,border-color,color] duration-100 disabled:pointer-events-none disabled:opacity-50',
        iconOnly ? 'w-7 justify-center' : 'px-2.5',
        variant === 'primary'
          ? ACTION
          : variant === 'ghost'
            ? 'text-muted hover:bg-hover hover:text-fg'
            : variant === 'onDark'
              ? 'text-log-dim hover:bg-log-btn hover:text-log-fg'
              : 'border border-border bg-surface text-fg-2 shadow-card hover:border-border-strong hover:text-fg',
        className,
      )}
    >
      <Icon className={cn('h-3.5 w-3.5', state === 'ok' && variant !== 'primary' && 'text-ok')} aria-hidden />
      {!iconOnly && <span>{state === 'ok' ? `${done} ✓` : state === 'fail' ? 'Copy failed' : label}</span>}
      <span className="sr-only" aria-live="polite">
        {state === 'ok' ? 'Copied to clipboard' : state === 'fail' ? 'Copy failed' : ''}
      </span>
    </button>
  )
}

/** Strong neutral action style. Exowatt orange stays reserved for "reached production". */
const ACTION = 'bg-fg text-surface hover:bg-fg/85'

/** The page's main action (Run demo, Check token, Opt in): strong neutral, never orange. */
export function ActionButton({
  children,
  onClick,
  disabled,
  type = 'button',
  className,
}: {
  children: ReactNode
  onClick?: () => void
  disabled?: boolean
  type?: 'button' | 'submit'
  className?: string
}) {
  return (
    <button
      type={type}
      onClick={onClick}
      disabled={disabled}
      className={cn(
        'inline-flex h-7 shrink-0 items-center gap-1.5 rounded-md px-2.5 text-[12px] font-medium whitespace-nowrap transition-[background-color,opacity] duration-100 disabled:pointer-events-none disabled:opacity-50',
        ACTION,
        className,
      )}
    >
      {children}
    </button>
  )
}

/** 12-hex chip with a copy button (roots, keys). */
export function HexChip({ value, label, className }: { value: string | null | undefined; label?: string; className?: string }) {
  return (
    <span className={cn('inline-flex min-w-0 items-center gap-1', className)}>
      <code className="mono truncate rounded-[5px] bg-selected px-1.5 py-px text-[12px] text-fg" title={value ?? undefined}>
        {hex12(value)}
      </code>
      {value && <CopyButton text={value} iconOnly variant="ghost" title={`Copy ${label ?? "value"}`} />}
    </span>
  )
}

/** A one-line command with a copy button; wraps instead of scrolling. */
export function CommandLine({ cmd, label = 'Copy command', className }: { cmd: string; label?: string; className?: string }) {
  return (
    <div className={cn('flex min-w-0 items-start gap-2 rounded-lg bg-log-bg py-1.5 pr-1.5 pl-3', className)}>
      <code className="mono min-w-0 flex-1 py-[3px] text-[12px] leading-[18px] break-all text-log-fg">
        <span className="text-log-dim select-none">$ </span>
        {cmd}
      </code>
      <CopyButton
        text={cmd}
        iconOnly
        variant="onDark"
        title={label}
      />
    </div>
  )
}

/** A command on one line (truncated, full text on hover) with a copy button — for tight cards. */
export function CmdChip({ cmd, label = 'Copy command', className }: { cmd: string; label?: string; className?: string }) {
  return (
    <span className={cn('inline-flex h-7 max-w-full min-w-0 items-center gap-1 rounded-md bg-log-bg pr-0.5 pl-2.5', className)}>
      <code className="mono min-w-0 truncate text-[12px] text-log-fg" title={cmd}>
        {cmd}
      </code>
      <CopyButton text={cmd} iconOnly variant="onDark" title={label} className="h-6 w-6" />
    </span>
  )
}

/**
 * Hits vs frontier as one proportion bar: ledger hits in the quiet track tone, new nodes in the
 * info hue, the count beside it. A zero frontier still shows a full bar of hits.
 */
export function NodesBar({ hits, frontier, className, wide = false }: { hits: number; frontier: number; className?: string; wide?: boolean }) {
  const total = hits + frontier
  const f = total ? frontier / total : 0
  return (
    <span className={cn('inline-flex min-w-0 items-center gap-2', className)} title={`${count(hits)} ledger hits, ${count(frontier)} new nodes`}>
      <span className={cn('relative h-1.5 shrink-0 overflow-hidden rounded-full bg-track-strong', wide ? 'w-24' : 'w-14')} aria-hidden>
        {frontier > 0 && <span className="absolute inset-y-0 right-0 rounded-full bg-run" style={{ width: `max(3px, ${f * 100}%)` }} />}
      </span>
      <span className="tabular text-[12px] whitespace-nowrap text-fg-2">
        {count(hits)}
        <span className="text-subtle"> / </span>
        <span className={frontier ? 'text-run-ink' : 'text-subtle'}>{count(frontier)}</span>
      </span>
      <span className="sr-only">{`${count(hits)} ledger hits, ${count(frontier)} new`}</span>
    </span>
  )
}

export function DemoBadge({ className }: { className?: string }) {
  return (
    <span
      className={cn('inline-flex h-5 items-center gap-1 rounded-[5px] bg-warn-soft px-1.5 text-[11px] font-medium whitespace-nowrap text-warn-ink', className)}
      title="This view shows demo data (CICD_DEMO_MODE)"
    >
      <FlaskConical className="h-3 w-3" aria-hidden />
      Sample data
    </span>
  )
}

const TABS = [
  { to: '/mbs', label: 'Overview', end: true },
  { to: '/mbs/submissions', label: 'Submissions', end: false },
  { to: '/mbs/repos', label: 'Repositories', end: false },
  { to: '/mbs/ledger', label: 'Ledger', end: false },
  { to: '/mbs/how-it-works', label: 'How it works', end: false },
]

/** The MBS pages as a tab strip under the header; wraps on small screens. */
export function MbsTabs({ className }: { className?: string }) {
  return (
    <nav aria-label="MBS" className={cn('-mt-1 mb-5 flex flex-wrap gap-x-1 gap-y-1 border-b border-border', className)}>
      {TABS.map((t) => (
        <NavLink
          key={t.to}
          to={t.to}
          end={t.end}
          className={({ isActive }) =>
            cn(
              '-mb-px inline-flex h-9 items-center border-b-2 px-2.5 text-[13px] transition-colors',
              isActive ? 'border-brand font-medium text-fg' : 'border-transparent text-muted hover:text-fg',
            )
          }
        >
          {t.label}
        </NavLink>
      ))}
    </nav>
  )
}

/** A soft inline notice (403, failed action) — the app has no toasts. */
export function Notice({ tone = 'warn', children, className, onDismiss }: { tone?: 'warn' | 'fail' | 'ok'; children: ReactNode; className?: string; onDismiss?: () => void }) {
  const t = TONES[tone]
  return (
    <div role="status" className={cn('flex items-start gap-2 rounded-lg px-3 py-2 text-[12.5px]', t.chip, t.ink, className)}>
      {tone === 'ok' ? <Check className="mt-px h-4 w-4 shrink-0" aria-hidden /> : <TriangleAlert className="mt-px h-4 w-4 shrink-0" aria-hidden />}
      <div className="min-w-0 flex-1 break-words">{children}</div>
      {onDismiss && (
        <button type="button" onClick={onDismiss} className="shrink-0 rounded px-1 text-[12px] font-medium underline-offset-2 hover:underline">
          Dismiss
        </button>
      )}
    </div>
  )
}

/** Section heading inside a page (outside panels). */
export function SectionTitle({ children, aside, id }: { children: ReactNode; aside?: ReactNode; id?: string }) {
  return (
    <div className="mb-2.5 flex min-w-0 flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
      <h2 id={id} className="text-[13px] font-semibold text-fg">
        {children}
      </h2>
      {aside && <div className="flex flex-wrap items-center gap-3 text-[12px] text-muted">{aside}</div>}
    </div>
  )
}

/** Header + tabs + body shared by the five MBS pages. */
export function MbsPage({
  crumbs,
  actions,
  children,
  tabs = true,
}: {
  crumbs?: Crumb[]
  actions?: ReactNode
  children: ReactNode
  tabs?: boolean
}) {
  return (
    <>
      <PageHeader title="MBS" subtitle="Merkle Build Service" crumbs={crumbs} actions={actions} />
      <PageBody className="page-in">
        {tabs && <MbsTabs />}
        {children}
      </PageBody>
    </>
  )
}

/** The honest error state for an MBS query (404 = MBS not on this server yet). */
export function LoadError({ error, what, onRetry }: { error: unknown; what: string; onRetry?: () => void }) {
  const status = error instanceof ApiError ? error.status : null
  const detail =
    status === 404
      ? `MBS has no ${what} here yet — the Merkle Build Service API is not enabled on this server.`
      : status === 403
        ? `Your session is not allowed to read ${what}.`
        : error instanceof Error
          ? error.message
          : 'The server returned an error.'
  return (
    <Panel>
      <UpstreamNotice
        problem={{ upstream: 'MBS', reason: status === 404 ? 'http' : 'unreachable', detail }}
        title={status === 404 ? 'MBS is not available yet' : `Can't load ${what}`}
        onRetry={status === 404 ? undefined : onRetry}
      />
    </Panel>
  )
}
