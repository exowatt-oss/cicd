/**
 * LMNOP's run schedule: the header pill (the schedule at a glance) and the editor it opens.
 * Everyone can open it; only LMNOP admins (`can_edit`, LMNOP_ADMIN_EMAILS) change it or press
 * Run now. The agent itself is started by a 15-minute check that runs no model unless a run is due.
 */
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { CalendarClock, ChevronDown, Lock, Play, TriangleAlert } from 'lucide-react'

import {
  useCancelLmnopRunNow,
  useLmnopRunNow,
  useLmnopSchedule,
  useSetLmnopSchedule,
  type LmnopSchedule,
  type LmnopScheduleIn,
  type LmnopScheduleMode,
  type LmnopSummary,
} from '@/api/lmnop'
import { Button, Segmented, Skeleton } from '@/components/ui'
import { cn, formatRelative } from '@/lib/format'
import {
  EVERY_HOURS,
  WEEKDAYS_LONG,
  countdownShort,
  describeSchedule,
  hhmm,
  localHour,
  localZone,
  nextSlot,
  pillState,
  slotHours,
  utcLabel,
  whenLocal,
} from '@/lib/lmnop'
import { useNow } from '@/lib/useNow'

// ----------------------------------------------------------------- header pill

export function SchedulePill({ s }: { s: LmnopSummary }) {
  const [open, setOpen] = useState(false)
  const p = pillState(s)
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-haspopup="dialog"
        aria-label={`Run schedule: ${p.label}${p.requested ? ', run requested' : ''}`}
        title="Run schedule"
        className={cn(
          'inline-flex h-7 items-center gap-2 rounded-full border pr-2 pl-2 text-[12px] font-medium whitespace-nowrap transition-[border-color,color] duration-100',
          p.tone === 'ok'
            ? 'border-border bg-surface text-fg-2 shadow-card hover:border-border-strong hover:text-fg'
            : 'border-warn/40 bg-warn-soft text-warn-ink hover:border-warn/70',
        )}
      >
        <span className={cn('h-2 w-2 shrink-0 rounded-full', p.tone === 'ok' ? 'bg-ok' : 'bg-warn')} aria-hidden />
        <span>
          {p.label}
          {p.requested && <span className="font-normal text-muted"> · run requested</span>}
        </span>
        <ChevronDown className="h-3.5 w-3.5 shrink-0 opacity-60" aria-hidden />
      </button>
      {open && <ScheduleDialog s={s} onClose={() => setOpen(false)} />}
    </>
  )
}

// ----------------------------------------------------------------- dialog

const MODES: { value: LmnopScheduleMode; label: string }[] = [
  { value: 'paused', label: 'Paused' },
  { value: 'every_n_hours', label: 'Every N hours' },
  { value: 'daily', label: 'Daily' },
  { value: 'weekly', label: 'Weekly' },
]

const pick = (x: LmnopScheduleIn): LmnopScheduleIn => ({
  mode: x.mode,
  every_hours: x.every_hours,
  hour_utc: x.hour_utc,
  weekday: x.weekday,
})

function ScheduleDialog({ s, onClose }: { s: LmnopSummary; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  const q = useLmnopSchedule(true)
  useEffect(() => {
    const el = ref.current
    if (el && !el.open) el.showModal()
  }, [])
  const close = () => ref.current?.close()
  return (
    <dialog
      ref={ref}
      onClose={onClose}
      aria-labelledby="lmnop-schedule-title"
      className="pop-in m-auto w-[min(31rem,calc(100vw-2rem))] rounded-xl border border-border bg-surface p-0 text-fg shadow-pop backdrop:bg-overlay"
    >
      <div className="flex flex-col gap-4 p-5">
        <div className="flex items-start gap-3">
          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-[10px] bg-selected text-muted">
            <CalendarClock className="h-[18px] w-[18px]" aria-hidden />
          </span>
          <div className="min-w-0">
            <h2 id="lmnop-schedule-title" className="text-[15px] font-semibold">
              Run schedule
            </h2>
            <p className="mt-1 text-[13px] text-pretty text-muted">
              LMNOP checks every {q.data?.tick_minutes ?? s.tick_minutes ?? 15} minutes and starts only when a run is
              due. Hours are UTC.
            </p>
          </div>
        </div>
        {q.data ? (
          <ScheduleForm key={q.data.updated_at ?? 'x'} sch={q.data} onDone={close} />
        ) : q.isError ? (
          <>
            <p className="flex items-start gap-2 text-[13px] text-fail-ink">
              <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
              Couldn't load the schedule{q.error instanceof Error && q.error.message !== 'API error' ? `: ${q.error.message}` : ''}.
            </p>
            <div className="flex justify-end">
              <Button onClick={close}>Close</Button>
            </div>
          </>
        ) : (
          <div className="space-y-3" aria-busy="true">
            <Skeleton className="h-7 w-[19rem] max-w-full" />
            <Skeleton className="h-8 w-48" />
            <Skeleton className="h-16 w-full" />
          </div>
        )}
      </div>
    </dialog>
  )
}

function ScheduleForm({ sch, onDone }: { sch: LmnopSchedule; onDone: () => void }) {
  const now = useNow(1000)
  const saved = pick(sch)
  const [draft, setDraft] = useState<LmnopScheduleIn>(saved)
  const [confirming, setConfirming] = useState(false)
  const save = useSetLmnopSchedule(describeSchedule)
  const runNow = useLmnopRunNow()
  const cancel = useCancelLmnopRunNow()
  const edit = sch.can_edit
  // Read-only (or edit rights lost mid-way): always the stored schedule, never a stale draft.
  const view = edit ? draft : saved
  const changed = edit && describeSchedule(draft) !== describeSchedule(saved)
  const set = (patch: Partial<LmnopScheduleIn>) => setDraft((d) => ({ ...d, ...patch }))
  const error = save.error ?? runNow.error ?? cancel.error
  const running = sch.running_run_id != null
  const requested = !!sch.run_requested_at
  const zone = localZone(now)

  // What the preview shows: the server's answer for the saved schedule (it knows about catch-up
  // and requests); the draft's own next slot once it differs.
  const nextIso = changed ? isoOrNull(nextSlot(view, now)) : sch.next_run_at
  return (
    <form
      className="flex flex-col gap-4"
      onSubmit={(e) => {
        e.preventDefault()
        if (!edit || !changed || save.isPending) return
        save.mutate(draft, { onSuccess: onDone })
      }}
    >
      <fieldset disabled={!edit} className="flex min-w-0 flex-col gap-3">
        <legend className="sr-only">Schedule</legend>
        <Segmented
          label="How often LMNOP runs"
          value={view.mode}
          options={MODES}
          onChange={(mode) => set({ mode })}
          disabled={!edit}
          className="max-w-full self-start overflow-hidden"
        />
        {view.mode === 'every_n_hours' && (
          <Row>
            <span>Every</span>
            <Select
              label="Hours between runs"
              value={view.every_hours}
              onChange={(every_hours) => set({ every_hours })}
              options={EVERY_HOURS.map((n) => ({ value: n, label: String(n) }))}
            />
            <span>{view.every_hours === 1 ? 'hour' : 'hours'}</span>
            <span className="basis-full text-[12px] text-subtle tabular">
              at {slotHours(view.every_hours)} UTC
            </span>
          </Row>
        )}
        {(view.mode === 'daily' || view.mode === 'weekly') && (
          <Row>
            {view.mode === 'weekly' && (
              <>
                <span>On</span>
                <Select
                  label="Weekday"
                  value={view.weekday}
                  onChange={(weekday) => set({ weekday })}
                  options={WEEKDAYS_LONG.map((d, i) => ({ value: i, label: d }))}
                />
              </>
            )}
            <span>at</span>
            <Select
              label="Hour (UTC)"
              value={view.hour_utc}
              onChange={(hour_utc) => set({ hour_utc })}
              options={Array.from({ length: 24 }, (_, h) => {
                const local = localHour(h, now)
                return { value: h, label: local ? `${hhmm(h)} UTC · ${local} ${zone}` : `${hhmm(h)} UTC` }
              })}
            />
          </Row>
        )}
        {view.mode === 'paused' && (
          <p className="text-[13px] text-muted">
            Nothing runs on its own.{sch.enabled && ' Run now still starts a run.'}
          </p>
        )}
      </fieldset>

      <dl className="space-y-1.5 rounded-lg border border-border bg-surface-2 px-3.5 py-3 text-[12.5px]">
        {!sch.enabled ? (
          <Fact label="Next run">
            <span className="text-warn-ink">
              Never: <Code>LMNOP_ENABLED</Code> is false, so nothing runs, Run now included.
            </span>
          </Fact>
        ) : (
          <Fact label={changed ? 'First run' : 'Next run'}>
            {nextIso ? (
              <>
                <span className="text-fg">{utcLabel(nextIso, now)}</span>
                <span className="text-subtle"> · {whenLocal(nextIso, now)} your time</span>
                {!changed && <span className="text-subtle"> · in {countdownShort(nextIso, now)}</span>}
              </>
            ) : (
              <span className="text-muted">None scheduled</span>
            )}
          </Fact>
        )}
        {running && (
          <Fact label="Now">
            <span className="text-run-ink">Run #{sch.running_run_id} is in progress</span>
            <span className="text-subtle"> · nothing else starts until it ends</span>
          </Fact>
        )}
        {requested && (
          <Fact label="Requested">
            <span className="text-fg">Run now</span>
            <span className="text-subtle"> by {sch.run_requested_by ?? 'you'} · starts at the next check</span>
            {edit && (
              <button
                type="button"
                onClick={() => cancel.mutate()}
                disabled={cancel.isPending}
                className="ml-2 font-medium text-muted underline-offset-2 hover:text-fg hover:underline disabled:opacity-50"
              >
                Withdraw
              </button>
            )}
          </Fact>
        )}
        <Fact label="Changed">
          {sch.updated_by && sch.updated_by !== 'default' ? (
            <span className="text-muted">
              by {sch.updated_by}
              {sch.updated_at && <> · {formatRelative(sch.updated_at, now)}</>}
            </span>
          ) : (
            <span className="text-muted">never (the default, daily at 09:00 UTC)</span>
          )}
        </Fact>
      </dl>
      {changed && edit && (
        <p className="-mt-2 text-[12px] text-pretty text-subtle">
          Applies from its next slot; a slot that already passed isn't run late.
        </p>
      )}

      {sch.problem && (
        <p className="flex items-start gap-2 text-[12.5px] text-warn-ink">
          <TriangleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
          {sch.problem}
        </p>
      )}
      {error && (
        <p role="alert" className="text-[13px] text-fail-ink">
          {error instanceof Error ? sentence(error.message) : 'That didn’t work.'}
        </p>
      )}

      {!edit ? (
        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 border-t border-border pt-4">
          <p className="flex min-w-0 items-center gap-1.5 text-[12px] text-muted">
            <Lock className="h-3.5 w-3.5 shrink-0" aria-hidden />
            Only LMNOP admins can change the schedule or start a run.
          </p>
          <Button onClick={onDone} className="ml-auto">
            Close
          </Button>
        </div>
      ) : confirming ? (
        <div className="flex flex-col gap-3 border-t border-border pt-4">
          <p className="text-[13px] text-pretty text-fg-2">
            <span className="font-medium text-fg">Start a run at the next check?</span> Within{' '}
            {sch.tick_minutes} minutes LMNOP reads the fleet and may open fix PRs, still at most one per repo per UTC
            day.
          </p>
          <div className="flex justify-end gap-2">
            <Button onClick={() => setConfirming(false)}>Back</Button>
            <Button
              variant="primary"
              disabled={runNow.isPending}
              onClick={() => runNow.mutate(undefined, { onSettled: () => setConfirming(false) })}
            >
              {runNow.isPending ? 'Requesting…' : 'Confirm: run now'}
            </Button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2 border-t border-border pt-4">
          <Button
            onClick={() => setConfirming(true)}
            disabled={!sch.enabled || running || requested}
            title={
              !sch.enabled
                ? 'LMNOP is switched off (LMNOP_ENABLED=false)'
                : running
                  ? 'A run is in progress'
                  : requested
                    ? 'A run is already requested'
                    : 'Start a run at the next check, whatever the schedule'
            }
          >
            <Play className="h-3 w-3" aria-hidden />
            Run now
          </Button>
          <div className="ml-auto flex gap-2">
            <Button onClick={onDone}>{changed ? 'Cancel' : 'Close'}</Button>
            <button
              type="submit"
              disabled={!changed || save.isPending}
              className="inline-flex h-7 items-center rounded-md bg-brand px-3 text-[12px] font-medium text-white transition-colors hover:bg-brand/90 disabled:opacity-40"
            >
              {save.isPending ? 'Saving…' : 'Save'}
            </button>
          </div>
        </div>
      )}
    </form>
  )
}

// ----------------------------------------------------------------- bits

function Row({ children }: { children: ReactNode }) {
  return <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1.5 text-[13px] text-fg-2">{children}</div>
}

function Select<T extends number>({
  label,
  value,
  onChange,
  options,
}: {
  label: string
  value: T
  onChange: (v: T) => void
  options: { value: T; label: string }[]
}) {
  return (
    <label className="inline-flex min-w-0">
      <span className="sr-only">{label}</span>
      <select
        value={value}
        onChange={(e) => onChange(Number(e.target.value) as T)}
        className="tabular h-8 max-w-full min-w-0 rounded-md border border-border bg-surface px-2 text-[13px] text-fg focus:border-border-strong focus:outline-none disabled:opacity-60"
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </label>
  )
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[5.5rem_minmax(0,1fr)] gap-x-2">
      <dt className="text-subtle">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  )
}

function Code({ children }: { children: ReactNode }) {
  return <code className="mono rounded bg-selected px-1 py-px text-[11.5px] whitespace-nowrap text-fg">{children}</code>
}

const isoOrNull = (t: number | null) => (t == null ? null : new Date(t).toISOString())

const sentence = (m: string) => {
  const t = m.trim()
  return t ? `${t[0].toUpperCase()}${t.slice(1)}${/[.!?]$/.test(t) ? '' : '.'}` : 'That didn’t work.'
}
