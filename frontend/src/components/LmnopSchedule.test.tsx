import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  useCancelLmnopRunNow,
  useLmnopRunNow,
  useLmnopSchedule,
  useSetLmnopSchedule,
  type LmnopSchedule,
  type LmnopSummary,
} from '@/api/lmnop'

import { SchedulePill } from './LmnopSchedule'

vi.mock('@/api/lmnop', () => ({
  useLmnopSchedule: vi.fn(),
  useSetLmnopSchedule: vi.fn(),
  useLmnopRunNow: vi.fn(),
  useCancelLmnopRunNow: vi.fn(),
}))

// jsdom has no <dialog> modal API.
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
    this.setAttribute('open', '')
  }
  HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
    this.removeAttribute('open')
    this.dispatchEvent(new Event('close'))
  }
})

const NOW = Date.parse('2026-10-26T14:30:00Z')

const SUMMARY = {
  enabled: true,
  schedule: '0 9 * * *',
  next_run_at: '2026-10-27T09:00:00Z',
  last_run: null,
  window_days: 7,
  totals: { runs: 3, prs_opened: 4, prs_merged: 2, repos_touched: 3 },
  today: { date: '2026-10-26', prs_opened: 0, repos_with_pr_today: [] },
  github_app: { configured: true, slug: 'exowatt-lmnop' },
  schedule_mode: 'daily',
  schedule_description: 'Daily at 09:00 UTC',
  switched_off: false,
  run_requested_at: null,
  run_requested_by: null,
  next_tick_at: '2026-10-26T14:45:00Z',
  tick_minutes: 15,
} satisfies LmnopSummary

const SCHEDULE: LmnopSchedule = {
  mode: 'daily',
  every_hours: 6,
  hour_utc: 9,
  weekday: 0,
  description: 'Daily at 09:00 UTC',
  cron: '0 9 * * *',
  enabled: true,
  next_run_at: '2026-10-27T09:00:00Z',
  next_slot_at: '2026-10-27T09:00:00Z',
  next_tick_at: '2026-10-26T14:45:00Z',
  tick_minutes: 15,
  due: false,
  running_run_id: null,
  run_requested_at: null,
  run_requested_by: null,
  updated_by: 'farce@exowatt.com',
  updated_at: '2026-10-26T12:30:00Z',
  can_edit: true,
  history: [],
  problem: null,
}

const mut = () => ({ mutate: vi.fn(), isPending: false, error: null })
let save: ReturnType<typeof mut>
let runNow: ReturnType<typeof mut>
let cancel: ReturnType<typeof mut>

function setup(schedule: Partial<LmnopSchedule> = {}, summary: Partial<LmnopSummary> = {}) {
  vi.mocked(useLmnopSchedule).mockReturnValue({ data: { ...SCHEDULE, ...schedule }, isError: false } as never)
  render(<SchedulePill s={{ ...SUMMARY, ...summary }} />)
  fireEvent.click(screen.getByRole('button', { name: /daily at 09:00 utc|paused|every|weekly|switched off/i }))
  return screen.getByRole('dialog')
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  save = mut()
  runNow = mut()
  cancel = mut()
  vi.mocked(useSetLmnopSchedule).mockReturnValue(save as never)
  vi.mocked(useLmnopRunNow).mockReturnValue(runNow as never)
  vi.mocked(useCancelLmnopRunNow).mockReturnValue(cancel as never)
})

describe('SchedulePill', () => {
  it('shows the schedule from the summary and opens the editor', () => {
    const d = setup()
    expect(within(d).getByRole('heading', { name: 'Run schedule' })).toBeInTheDocument()
    expect(within(d).getByRole('radio', { name: 'Daily' })).toHaveAttribute('aria-checked', 'true')
    expect(within(d).getByRole('combobox', { name: 'Hour (UTC)' })).toHaveValue('9')
    expect(within(d).getByText('Tue 09:00 UTC')).toBeInTheDocument()
    expect(within(d).getByText(/by farce@exowatt\.com/)).toBeInTheDocument()
    // nothing changed yet: nothing to save
    expect(within(d).getByRole('button', { name: 'Save' })).toBeDisabled()
  })

  it('saves a new schedule: every 6 hours', () => {
    const d = setup()
    fireEvent.click(within(d).getByRole('radio', { name: 'Every N hours' }))
    const every = within(d).getByRole('combobox', { name: 'Hours between runs' })
    fireEvent.change(every, { target: { value: '6' } })
    expect(within(d).getByText('at 00:00 · 06:00 · 12:00 · 18:00 UTC')).toBeInTheDocument()
    // the preview follows the draft: the next 6-hour slot after 14:30 UTC
    expect(within(d).getByText('First run')).toBeInTheDocument()
    expect(within(d).getByText('Mon 18:00 UTC')).toBeInTheDocument()
    fireEvent.click(within(d).getByRole('button', { name: 'Save' }))
    expect(save.mutate).toHaveBeenCalledWith(
      { mode: 'every_n_hours', every_hours: 6, hour_utc: 9, weekday: 0 },
      expect.objectContaining({ onSuccess: expect.any(Function) }),
    )
  })

  it('saves weekly with a weekday and hour, and paused', () => {
    const d = setup()
    fireEvent.click(within(d).getByRole('radio', { name: 'Weekly' }))
    fireEvent.change(within(d).getByRole('combobox', { name: 'Weekday' }), { target: { value: '4' } })
    fireEvent.change(within(d).getByRole('combobox', { name: 'Hour (UTC)' }), { target: { value: '16' } })
    fireEvent.click(within(d).getByRole('button', { name: 'Save' }))
    expect(save.mutate.mock.calls[0][0]).toEqual({ mode: 'weekly', every_hours: 6, hour_utc: 16, weekday: 4 })
    fireEvent.click(within(d).getByRole('radio', { name: 'Paused' }))
    expect(within(d).getByText('Nothing runs on its own. Run now still starts a run.')).toBeInTheDocument()
    expect(within(d).getByText('None scheduled')).toBeInTheDocument()
  })

  it('asks before Run now, then requests it', () => {
    const d = setup()
    fireEvent.click(within(d).getByRole('button', { name: 'Run now' }))
    expect(within(d).getByText('Start a run at the next check?')).toBeInTheDocument()
    expect(runNow.mutate).not.toHaveBeenCalled()
    fireEvent.click(within(d).getByRole('button', { name: 'Confirm: run now' }))
    expect(runNow.mutate).toHaveBeenCalledTimes(1)
  })

  it('shows a pending request with Withdraw, and blocks a second one', () => {
    const d = setup(
      { run_requested_at: '2026-10-26T14:20:00Z', run_requested_by: 'farce@exowatt.com', next_run_at: '2026-10-26T14:45:00Z' },
      { run_requested_at: '2026-10-26T14:20:00Z' },
    )
    expect(screen.getByRole('button', { name: /, run requested/ })).toBeInTheDocument()
    expect(within(d).getByText('Requested')).toBeInTheDocument()
    expect(within(d).getByRole('button', { name: 'Run now' })).toBeDisabled()
    fireEvent.click(within(d).getByRole('button', { name: 'Withdraw' }))
    expect(cancel.mutate).toHaveBeenCalledTimes(1)
  })

  it('blocks Run now while a run is in progress or when switched off', () => {
    let d = setup({ running_run_id: 12 })
    expect(within(d).getByText('Run #12 is in progress')).toBeInTheDocument()
    expect(within(d).getByRole('button', { name: 'Run now' })).toBeDisabled()
    cleanup()
    d = setup({ enabled: false }, { switched_off: true, enabled: false })
    expect(within(d).getByText(/is false, so nothing runs/)).toBeInTheDocument()
    expect(within(d).getByRole('button', { name: 'Run now' })).toBeDisabled()
  })

  it('is read-only for non-admins, with a quiet note', () => {
    const d = setup({ can_edit: false })
    expect(within(d).getByText('Only LMNOP admins can change the schedule or start a run.')).toBeInTheDocument()
    expect(within(d).queryByRole('button', { name: 'Save' })).toBeNull()
    expect(within(d).queryByRole('button', { name: 'Run now' })).toBeNull()
    for (const r of within(d).getAllByRole('radio')) expect(r).toBeDisabled()
    expect(within(d).getByRole('combobox', { name: 'Hour (UTC)' })).toBeDisabled()
    fireEvent.click(within(d).getByRole('button', { name: 'Close' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('shows a failed save inline', () => {
    save.error = new Error('only LMNOP admins (LMNOP_ADMIN_EMAILS) can change the schedule') as never
    const d = setup()
    expect(within(d).getByRole('alert')).toHaveTextContent('Only LMNOP admins (LMNOP_ADMIN_EMAILS) can change the schedule.')
  })

  it('reads "Paused" and "Switched off" in the pill', () => {
    render(<SchedulePill s={{ ...SUMMARY, enabled: false, schedule: '', schedule_mode: 'paused', schedule_description: 'Paused' }} />)
    expect(screen.getByRole('button', { name: /paused/i })).toBeInTheDocument()
    render(<SchedulePill s={{ ...SUMMARY, enabled: false, switched_off: true }} />)
    expect(screen.getByRole('button', { name: /switched off/i })).toBeInTheDocument()
  })
})
