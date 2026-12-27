import { Link } from 'react-router-dom'

import { useRunnerAnalytics, type RunnerAnalyticsOut } from '@/api/analytics'
import { HistoryNote, Kpi, KpiRow, NotConfigured, RangeControl } from '@/components/analytics'
import { Columns, TimeChart } from '@/components/charts'
import { Empty, PageBody, PageHeader, Panel, Skeleton } from '@/components/ui'
import { SERIES } from '@/lib/chartColors'
import { cn, formatDuration } from '@/lib/format'
import { dur, useRange } from '@/lib/range'
import { percent } from '@/lib/scales'

const RANGE = [
  { value: 7, label: '7 days' },
  { value: 30, label: '30 days' },
]

const TH = 'px-3 py-2 text-left text-[12px] font-normal text-muted'

function dayLabel(day: string): string {
  return new Date(`${day}T12:00:00Z`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

function TtoHistogram({ data }: { data: RunnerAnalyticsOut }) {
  const bins = data.tto_bins
  if (!bins.length) return <Empty>No runner has come online in this range.</Empty>
  const width = bins[0].hi - bins[0].lo
  const p50 = data.tto.p50
  return (
    <div className="px-4 pt-3 pb-4">
      <Columns
        caption={`VM created → runner online · ${width}s bins`}
        ariaLabel={`Time to online histogram; p50 ${dur(p50)}`}
        tick={(v) => String(v)}
        marker={p50 != null ? { at: p50 / width, label: `p50 ${formatDuration(p50)}` } : undefined}
        items={bins.map((b) => ({
          key: String(b.lo),
          label: `${b.lo}s`,
          value: b.n,
          title: `${b.lo}–${b.hi}s: ${b.n} runner${b.n === 1 ? '' : 's'}`,
        }))}
      />
    </div>
  )
}

function JobsPerDay({ data }: { data: RunnerAnalyticsOut }) {
  return (
    <div className="px-4 pt-3 pb-4">
      <Columns
        caption="Jobs started per day (failed in red)"
        ariaLabel={`${data.jobs} runner jobs over ${data.daily.length} days`}
        items={data.daily.map((d) => ({
          key: d.day,
          label: dayLabel(d.day),
          value: d.jobs,
          part: d.failed,
          title: `${dayLabel(d.day)}: ${d.jobs} job${d.jobs === 1 ? '' : 's'}${d.failed ? `, ${d.failed} failed` : ''} · busy ${formatDuration(d.busy_s)}`,
        }))}
      />
    </div>
  )
}

function Utilization({ data }: { data: RunnerAnalyticsOut }) {
  return (
    <div className="px-4 pt-3 pb-4">
      <Columns
        caption={`Busy share of ${data.capacity ?? '?'} runner slots, per day`}
        ariaLabel="Runner utilization per day"
        tick={(v) => `${v}%`}
        items={data.daily.map((d) => {
          const u = (d.utilization ?? 0) * 100
          return {
            key: d.day,
            label: dayLabel(d.day),
            value: Number(u.toFixed(2)),
            title: `${dayLabel(d.day)}: ${u < 0.1 && u > 0 ? '<0.1' : u.toFixed(1)}% busy · ${formatDuration(d.busy_s)} running jobs · ${formatDuration(d.vm_s)} VM time`,
          }
        })}
      />
    </div>
  )
}

function Groups({ data }: { data: RunnerAnalyticsOut }) {
  if (!data.groups.length) return <Empty>No jobs in this range.</Empty>
  return (
    <table className="w-full table-fixed text-[13px]">
      <thead>
        <tr className="border-b border-border">
          <th className={cn(TH, 'pl-4')}>Job</th>
          <th className={cn(TH, 'hidden w-[28%] md:table-cell')}>Repository · workflow</th>
          <th className={cn(TH, 'w-[64px] text-right')}>Jobs</th>
          <th className={cn(TH, 'w-[64px] text-right')}>Failed</th>
          <th className={cn(TH, 'w-[88px] pr-4 text-right')}>p50 run</th>
        </tr>
      </thead>
      <tbody>
        {data.groups.map((g) => (
          <tr key={`${g.repo}/${g.workflow}/${g.job_name}`} className="border-b border-row last:border-0">
            <td className="min-w-0 py-2 pr-3 pl-4">
              <div className="truncate text-fg">{g.job_name ?? <span className="text-subtle">no job (spare VM)</span>}</div>
              <div className="truncate text-[12px] text-subtle md:hidden">
                {[g.repo, g.workflow].filter(Boolean).join(' · ')}
              </div>
            </td>
            <td className="hidden min-w-0 px-3 py-2 md:table-cell">
              <span className="truncate text-muted">{[g.repo, g.workflow].filter(Boolean).join(' · ')}</span>
            </td>
            <td className="tabular px-3 py-2 text-right text-fg">{g.jobs}</td>
            <td className={cn('tabular px-3 py-2 text-right', g.failed ? 'text-fail-ink' : 'text-subtle')}>{g.failed}</td>
            <td className="tabular py-2 pr-4 pl-3 text-right text-fg-2">{dur(g.p50)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

export function ScalesetAnalyticsPage() {
  const [days, setDays] = useRange('days', [7, 30], 7)
  const { data, isLoading, isFetching } = useRunnerAnalytics(days)
  return (
    <>
      <PageHeader
        crumbs={[{ label: 'Runners', to: '/runners' }, { label: 'Analytics' }]}
        title="Runner analytics"
        actions={<RangeControl value={days} onChange={setDays} options={RANGE} />}
      />
      <PageBody className={cn('space-y-5 transition-opacity', isFetching && !isLoading && 'opacity-70')}>
        {isLoading || !data ? (
          <>
            <Skeleton className="h-[92px] w-full" />
            <Skeleton className="h-[300px] w-full" />
          </>
        ) : !data.configured ? (
          <Panel>
            <NotConfigured problems={data.problems} />
          </Panel>
        ) : (
          <>
            <KpiRow>
              <Kpi
                label={`Runner VMs · ${days}d`}
                value={data.jobs}
                hint={`${data.succeeded} succeeded · ${data.failed} failed${data.canceled ? ` · ${data.canceled} canceled` : ''}`}
                tone={data.failed ? undefined : undefined}
              />
              <Kpi label="Time to online p50" value={dur(data.tto.p50)} hint={`p95 ${dur(data.tto.p95)} · max ${dur(data.tto_max)}`} />
              <Kpi label="Queued → job start p50" value={dur(data.wait.p50)} hint={`p95 ${dur(data.wait.p95)}`} />
              <Kpi label="Job run p50" value={dur(data.duration.p50)} hint={`p95 ${dur(data.duration.p95)}`} />
              <Kpi
                label="Utilization"
                value={percent(data.utilization, data.utilization != null && data.utilization < 0.1 ? 1 : 0)}
                hint={`busy time of ${data.capacity ?? '?'} slots`}
              />
            </KpiRow>

            <div className="grid min-w-0 gap-5 xl:grid-cols-2">
              <Panel title="Time to online">
                <TtoHistogram data={data} />
              </Panel>
              <Panel title="Jobs per day">
                <JobsPerDay data={data} />
              </Panel>
            </div>

            <div className="grid min-w-0 gap-5 xl:grid-cols-2">
              <Panel title="Utilization">
                <Utilization data={data} />
              </Panel>
              <Panel title="Runner VMs over time" bodyClassName="px-4 pt-3 pb-4">
                <TimeChart
                  caption="Busy and booting VMs, sampled every minute"
                  ariaLabel="Scale-set runner VMs over time"
                  t0={Date.parse(data.since)}
                  t1={Date.parse(data.until)}
                  yMax={Math.max(data.capacity ?? 3, 1)}
                  refLine={data.capacity ? { value: data.capacity, label: `${data.capacity} slots` } : undefined}
                  emptyText={days > 7 ? 'Shown for 7 days or less.' : 'No samples in this range yet.'}
                  series={[
                    {
                      key: 'busy',
                      label: 'Busy',
                      color: SERIES.wp,
                      kind: 'area',
                      points: data.series.map((p) => ({ t: Date.parse(p.t), v: p.busy })),
                    },
                    {
                      key: 'provisioning',
                      label: 'Booting',
                      color: SERIES.bar,
                      kind: 'step',
                      points: data.series.map((p) => ({ t: Date.parse(p.t), v: p.provisioning })),
                    },
                  ]}
                />
              </Panel>
            </div>

            <Panel title="Jobs by workflow">
              <Groups data={data} />
            </Panel>

            <HistoryNote since={data.collecting_since}>
              From the pve-scaleset controller (it keeps its last 50 VMs; the collector keeps them for 35 days). Live
              VMs are on <Link to="/runners" className="underline underline-offset-2 hover:text-fg">Runners</Link>.
            </HistoryNote>
          </>
        )}
      </PageBody>
    </>
  )
}
