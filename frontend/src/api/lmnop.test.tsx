import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, fetchApi } from './client'
import {
  useCancelLmnopRunNow,
  useLmnopRunNow,
  useSetLmnopSchedule,
  type LmnopSchedule,
  type LmnopSummary,
} from './lmnop'

vi.mock('./client', async (orig) => ({ ...(await orig<typeof import('./client')>()), fetchApi: vi.fn() }))

const SCHEDULE = {
  mode: 'daily',
  every_hours: 6,
  hour_utc: 9,
  weekday: 0,
  description: 'Daily at 09:00 UTC',
  cron: '0 9 * * *',
  enabled: true,
  next_run_at: '2026-10-27T09:00:00Z',
  next_tick_at: '2026-10-26T14:45:00Z',
  tick_minutes: 15,
  run_requested_at: null,
  run_requested_by: null,
  updated_by: 'default',
  updated_at: '2026-10-20T00:00:00Z',
  can_edit: true,
} satisfies LmnopSchedule

const SUMMARY = {
  enabled: true,
  schedule: '0 9 * * *',
  schedule_mode: 'daily',
  schedule_description: 'Daily at 09:00 UTC',
  next_run_at: '2026-10-27T09:00:00Z',
} as LmnopSummary

let qc: QueryClient
const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
const describeIt = (v: { mode: string; every_hours: number }) =>
  v.mode === 'every_n_hours' ? `Every ${v.every_hours} hours` : 'other'

beforeEach(() => {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  qc.setQueryData(['lmnop', 'schedule'], SCHEDULE)
  qc.setQueryData(['lmnop', 'summary'], SUMMARY)
  vi.mocked(fetchApi).mockReset()
})

describe('schedule mutations', () => {
  it('PUTs the schedule, shows it at once, then refetches schedule and summary', async () => {
    let resolve!: (v: LmnopSchedule) => void
    vi.mocked(fetchApi).mockReturnValueOnce(new Promise((r) => (resolve = r)))
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    const { result } = renderHook(() => useSetLmnopSchedule(describeIt), { wrapper })
    const body = { mode: 'every_n_hours' as const, every_hours: 6, hour_utc: 9, weekday: 0 }
    act(() => result.current.mutate(body))
    // optimistic: before the server answers
    await waitFor(() =>
      expect(qc.getQueryData<LmnopSummary>(['lmnop', 'summary'])?.schedule_description).toBe('Every 6 hours'),
    )
    expect(qc.getQueryData<LmnopSchedule>(['lmnop', 'schedule'])?.mode).toBe('every_n_hours')
    expect(fetchApi).toHaveBeenCalledWith('/lmnop/schedule', { method: 'PUT', body })
    const server = { ...SCHEDULE, ...body, description: 'Every 6 hours', updated_by: 'farce@exowatt.com' }
    await act(async () => resolve(server))
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(qc.getQueryData<LmnopSchedule>(['lmnop', 'schedule'])?.updated_by).toBe('farce@exowatt.com')
    const keys = invalidate.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey))
    expect(keys).toEqual(expect.arrayContaining(['["lmnop","schedule"]', '["lmnop","summary"]']))
  })

  it('rolls back when the server refuses (403)', async () => {
    vi.mocked(fetchApi).mockRejectedValueOnce(new ApiError(403, { detail: 'only LMNOP admins' }))
    const { result } = renderHook(() => useSetLmnopSchedule(describeIt), { wrapper })
    act(() => result.current.mutate({ mode: 'every_n_hours', every_hours: 3, hour_utc: 9, weekday: 0 }))
    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(qc.getQueryData<LmnopSchedule>(['lmnop', 'schedule'])?.mode).toBe('daily')
    expect(qc.getQueryData<LmnopSummary>(['lmnop', 'summary'])?.schedule_description).toBe('Daily at 09:00 UTC')
    expect(result.current.error?.message).toBe('only LMNOP admins')
  })

  it('requests and withdraws Run now', async () => {
    vi.mocked(fetchApi).mockResolvedValueOnce({ ...SCHEDULE, run_requested_at: 'x', run_requested_by: 'me' })
    const run = renderHook(() => useLmnopRunNow('me@exowatt.com'), { wrapper })
    act(() => run.result.current.mutate())
    await waitFor(() => expect(run.result.current.isSuccess).toBe(true))
    expect(fetchApi).toHaveBeenLastCalledWith('/lmnop/run-now', { method: 'POST' })
    expect(qc.getQueryData<LmnopSummary>(['lmnop', 'summary'])?.run_requested_by).toBe('me@exowatt.com')
    vi.mocked(fetchApi).mockResolvedValueOnce(SCHEDULE)
    const cancel = renderHook(() => useCancelLmnopRunNow(), { wrapper })
    act(() => cancel.result.current.mutate())
    await waitFor(() => expect(cancel.result.current.isSuccess).toBe(true))
    expect(fetchApi).toHaveBeenLastCalledWith('/lmnop/run-now', { method: 'DELETE' })
    expect(qc.getQueryData<LmnopSchedule>(['lmnop', 'schedule'])?.run_requested_at).toBeNull()
  })
})
