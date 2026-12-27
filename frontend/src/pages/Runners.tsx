import { useState } from 'react'

import { useRunners } from '@/api/hooks'
import type { RecentRun, Runner, RunnersOut } from '@/api/types'
import { StatusBadge, StatusIcon } from '@/components/status'
import {
  Button,
  Empty,
  ExtLink,
  PageBody,
  PageHeader,
  Panel,
  Skeleton,
  Stat,
  Tag,
  Time,
  UpstreamNotice,
} from '@/components/ui'
import { useNow } from '@/lib/useNow'
import { useWidth } from '@/lib/useWidth'
import { cn, elapsedSince, formatDuration } from '@/lib/format'

const SEGMENTS = [
  { key: 'busy', label: 'Busy', cls: 'bg-run' },
  { key: 'idle', label: 'Idle', cls: 'bg-ok' },
  { key: 'provisioning', label: 'Provisioning', cls: 'bg-bar' },
  { key: 'deleting', label: 'Deleting', cls: 'bg-idle/50' },
] as const

const FREE = 'border border-dashed border-border-strong bg-transparent'

/** One block per VM slot: capacity is small enough to count, so we show the count. */
function CapacityMeter({ data }: { data: RunnersOut }) {
  const s = data.summary!
  const counts = s.counts
  const used = SEGMENTS.reduce((n, seg) => n + (counts[seg.key] ?? 0), 0)
  const cap = Math.max(s.capacity_max ?? used, used, 1)
  const free = Math.max(0, cap - used)
  return (
    <div className="min-w-0">
      <div className="flex items-baseline gap-2">
        <span className="tabular text-[28px] leading-8 font-semibold tracking-[-0.02em] text-fg">{used}</span>
        <span className="text-[13px] text-muted">of {cap} runner slots in use</span>
      </div>
      <div
        className="mt-4 flex h-7 w-full gap-1"
        role="img"
        aria-label={`${used} of ${cap} runner slots in use: ${SEGMENTS.map((g) => `${counts[g.key] ?? 0} ${g.label.toLowerCase()}`).join(', ')}, ${free} free`}
      >
        {SEGMENTS.flatMap((seg) =>
          Array.from({ length: counts[seg.key] ?? 0 }, (_, i) => (
            <div key={`${seg.key}-${i}`} className={cn('h-full flex-1 rounded-md', seg.cls)} />
          )),
        )}
        {Array.from({ length: free }, (_, i) => (
          <div key={`free-${i}`} className={cn('h-full flex-1 rounded-md', FREE)} />
        ))}
      </div>
      <ul className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-[12px] text-muted">
        {SEGMENTS.map((seg) => (
          <li key={seg.key} className="inline-flex items-center gap-1.5">
            <span className={cn('h-2 w-2 rounded-[2px]', seg.cls)} aria-hidden />
            <span className="tabular font-medium text-fg-2">{counts[seg.key] ?? 0}</span>
            {seg.label.toLowerCase()}
          </li>
        ))}
        <li className="inline-flex items-center gap-1.5">
          <span className={cn('h-2 w-2 rounded-[2px]', FREE)} aria-hidden />
          <span className="tabular font-medium text-fg-2">{free}</span>
          free
        </li>
      </ul>
    </div>
  )
}

/** `.github/workflows/tests.yml` → `tests.yml` (the controller reports the workflow file). */
function workflowName(w?: string | null): string | null {
  if (!w) return null
  const base = w.split('@')[0].split('/').pop()
  return base || w
}

const isFailed = (r?: string | null) => r === 'failure' || r === 'failed'

/** Time-to-online for the most recent runs, oldest → newest, with the p50 marked. */
function TtoChart({ runs, p50 }: { runs: RecentRun[]; p50?: number | null }) {
  const [hover, setHover] = useState<number | null>(null)
  const [box, W] = useWidth<HTMLDivElement>(640)
  const pts = runs.filter((r) => r.time_to_online_s != null).slice(0, 24).reverse()
  if (pts.length < 2) {
    return (
      <Empty>
        {pts.length === 1
          ? `One runner so far: online in ${formatDuration(pts[0].time_to_online_s)}. The chart fills in as jobs run.`
          : 'No runner has come online yet.'}
      </Empty>
    )
  }
  const H = 176
  const padL = 34
  const padB = 10
  const padT = 10
  const max = Math.max(...pts.map((p) => p.time_to_online_s!), p50 ?? 0, 1)
  // A round step that gives at most four gridlines above zero.
  const step = [5, 10, 15, 20, 30, 60, 120, 300, 600].find((st) => Math.ceil(max / st) <= 4) ?? 900
  const yMax = Math.max(step * Math.ceil(max / step), 20)
  const y = (v: number) => padT + (H - padT - padB) * (1 - v / yMax)
  const bw = (W - padL) / pts.length
  const ticks = Array.from({ length: Math.round(yMax / step) + 1 }, (_, i) => i * step)
  const h = hover != null ? pts[hover] : null
  const anyFailed = pts.some((p) => isFailed(p.result))
  return (
    <div ref={box} className="px-4 pt-3 pb-4">
      <div className="mb-3 flex min-h-5 flex-wrap items-center justify-between gap-2 text-[12px] text-muted">
        <span>VM created → runner online · last {pts.length} runners</span>
        <span className="tabular font-medium text-fg">
          {h
            ? `${h.vmid ?? h.name}${h.job_name || h.workflow ? ` · ${h.job_name ?? workflowName(h.workflow)}` : ''} · ${formatDuration(h.time_to_online_s)}`
            : p50 != null
              ? `p50 ${formatDuration(p50)}`
              : ''}
        </span>
      </div>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        width={W}
        height={H}
        className="block max-w-full overflow-visible"
        role="img"
        aria-label="Time to online per recent run"
      >
        {ticks.map((t) => (
          <g key={t}>
            <line x1={padL} x2={W} y1={y(t)} y2={y(t)} stroke="var(--grid)" strokeWidth={1} />
            <text
              x={padL - 8}
              y={y(t) + 3.5}
              textAnchor="end"
              fontSize={11}
              fill="var(--subtle)"
              style={{ fontVariantNumeric: 'tabular-nums' }}
            >
              {t}s
            </text>
          </g>
        ))}
        {pts.map((p, i) => {
          const v = p.time_to_online_s!
          const w = Math.min(bw * 0.5, 14)
          const x = padL + i * bw + (bw - w) / 2
          const failed = isFailed(p.result)
          const dim = hover != null && hover !== i
          return (
            <g
              key={`${p.name}-${i}`}
              tabIndex={0}
              className="outline-none"
              onMouseEnter={() => setHover(i)}
              onMouseLeave={() => setHover(null)}
              onFocus={() => setHover(i)}
              onBlur={() => setHover(null)}
              aria-label={`${p.name}: ${formatDuration(v)} to online`}
            >
              <rect x={padL + i * bw} y={padT} width={bw} height={H - padT - padB} fill="transparent" />
              <rect
                x={x}
                y={y(v)}
                width={w}
                height={Math.max(1, y(0) - y(v))}
                rx={2}
                fill={failed ? 'var(--fail)' : hover === i ? 'var(--bar-strong)' : 'var(--bar)'}
                opacity={dim ? 0.45 : 1}
                style={{ transition: 'opacity 120ms' }}
              />
            </g>
          )
        })}
        {p50 != null && (
          <line x1={padL} x2={W} y1={y(p50)} y2={y(p50)} stroke="var(--brand)" strokeWidth={1.25} strokeDasharray="4 3" />
        )}
        <line x1={padL} x2={W} y1={y(0)} y2={y(0)} stroke="var(--border-strong)" />
      </svg>
      <div className="mt-2 flex items-center gap-4 text-[12px] text-muted">
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-block h-0 w-4 border-t-[1.5px] border-dashed border-brand" aria-hidden />
          p50
        </span>
        {anyFailed && (
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block h-2 w-2 rounded-[2px] bg-fail" aria-hidden />
            job later failed
          </span>
        )}
      </div>
    </div>
  )
}

const TH = 'py-2 text-left text-[12px] font-normal text-muted'

function LiveRunners({ runners, now }: { runners: Runner[]; now: number }) {
  if (!runners.length) return <Empty>No runner VMs right now — the scale set is at zero.</Empty>
  return (
    <table className="w-full table-fixed text-[13px]">
      <thead>
        <tr className="border-b border-border">
          <th className={cn(TH, 'w-10 pl-4 sm:w-[116px]')}>
            <span className="sr-only sm:not-sr-only">State</span>
          </th>
          <th className={cn(TH, 'w-[64px] px-3')}>VMID</th>
          <th className={cn(TH, 'hidden w-[84px] px-3 md:table-cell')}>Node</th>
          <th className={cn(TH, 'px-3')}>Job</th>
          <th className={cn(TH, 'hidden w-[84px] px-3 text-right sm:table-cell')} title="VM created → runner online in GitHub">
            Online in
          </th>
          <th className={cn(TH, 'w-[76px] pr-4 text-right')}>For</th>
        </tr>
      </thead>
      <tbody>
        {runners.map((r) => {
          const since = r.job?.started_at ?? r.created_at
          return (
            <tr key={r.name} className="border-b border-row last:border-0">
              <td className="py-2.5 pl-4 align-top">
                <StatusBadge status={r.state} subtle collapse />
              </td>
              <td className="tabular px-3 py-2.5 align-top text-fg" title={r.name}>
                {r.vmid ?? '—'}
              </td>
              <td className="hidden px-3 py-2.5 align-top text-muted md:table-cell">{r.node ?? '—'}</td>
              <td className="min-w-0 px-3 py-2.5">
                {r.job ? (
                  <>
                    <ExtLink href={r.job.job_url ?? r.job.run_url} className="max-w-full font-medium">
                      <span className="truncate">{r.job.job_name ?? r.job.workflow ?? 'job'}</span>
                    </ExtLink>
                    <div className="truncate text-[12px] text-muted">
                      {[r.job.repo, r.job.job_name ? workflowName(r.job.workflow) : null].filter(Boolean).join(' · ')}
                    </div>
                  </>
                ) : (
                  <span className="text-muted">
                    {r.state === 'provisioning'
                      ? 'Booting…'
                      : r.state === 'deleting'
                        ? `Removing${r.reason ? ` · ${r.reason}` : ''}`
                        : r.state === 'busy'
                          ? // GitHub assigns the job before it reports which one (≈30 s)
                            'Job assigned · starting…'
                          : 'Waiting for a job'}
                  </span>
                )}
              </td>
              <td className="tabular hidden px-3 py-2.5 text-right align-top text-fg-2 sm:table-cell">
                {r.time_to_online_s != null ? formatDuration(r.time_to_online_s) : <span className="text-subtle">—</span>}
              </td>
              <td
                className="tabular py-2.5 pr-4 text-right align-top text-fg"
                title={r.job ? 'job running for' : 'VM up for'}
              >
                {formatDuration(elapsedSince(since, now))}
              </td>
            </tr>
          )
        })}
      </tbody>
    </table>
  )
}

function RecentRuns({ runs, now }: { runs: RecentRun[]; now: number }) {
  const withJob = runs.filter((r) => r.run_id || r.repo)
  const jobless = runs.length - withJob.length
  const [showJobless, setShowJobless] = useState<boolean | null>(null)
  const show = showJobless ?? withJob.length === 0
  const rows = show ? runs : withJob
  if (!runs.length) return <Empty>No runner VMs recorded yet.</Empty>
  return (
    <>
      <RecentTable runs={rows} now={now} />
      {jobless > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border px-4 py-2.5 text-[12px] text-muted">
          <span>
            {jobless} VM{jobless === 1 ? '' : 's'} ended without running a job (warm spares, failed boots).
          </span>
          <Button onClick={() => setShowJobless(!show)}>{show ? 'Hide them' : 'Show them'}</Button>
        </div>
      )}
    </>
  )
}

function RecentTable({ runs, now }: { runs: RecentRun[]; now: number }) {
  if (!runs.length) return <Empty>No jobs have run on scale-set runners yet.</Empty>
  return (
    <table className="w-full table-fixed text-[13px]">
      <thead>
        <tr className="border-b border-border">
          <th className={cn(TH, 'w-10 pl-4')}>
            <span className="sr-only">Result</span>
          </th>
          <th className={cn(TH, 'px-3')}>Job</th>
          <th className={cn(TH, 'hidden w-[96px] px-3 lg:table-cell')}>Runner</th>
          <th className={cn(TH, 'w-[84px] px-3 text-right')} title="VM created → runner online in GitHub">
            To online
          </th>
          <th className={cn(TH, 'hidden w-[96px] px-3 text-right md:table-cell')} title="Job queued → job started">
            Queue wait
          </th>
          <th className={cn(TH, 'hidden w-[84px] px-3 text-right sm:table-cell')}>Duration</th>
          <th className={cn(TH, 'w-[84px] pr-4 text-right sm:w-[96px]')}>Ended</th>
        </tr>
      </thead>
      <tbody>
        {runs.map((r, i) => (
          <tr key={`${r.name}-${i}`} className="border-b border-row last:border-0">
            <td className="py-2.5 pl-4 align-top">
              <StatusIcon status={r.result ?? 'unknown'} className="mt-0.5" />
            </td>
            <td className="min-w-0 px-3 py-2.5">
              {r.run_id || r.repo ? (
                <>
                  <ExtLink href={r.run_url} className="max-w-full font-medium">
                    <span className="truncate">{r.job_name ?? r.workflow ?? r.name}</span>
                  </ExtLink>
                  <div className="truncate text-[12px] text-muted">
                    {[r.repo, r.job_name ? workflowName(r.workflow) : null].filter(Boolean).join(' · ') || '—'}
                  </div>
                </>
              ) : (
                <>
                  <div className="truncate text-muted">VM ended without a job</div>
                  <div className="truncate text-[12px] text-subtle">{r.delete_reason ?? '—'}</div>
                </>
              )}
            </td>
            <td className="hidden truncate px-3 py-2.5 align-top lg:table-cell">
              <span className="tabular text-fg-2" title={r.name}>
                {r.vmid ?? r.name}
              </span>
            </td>
            <td className="tabular px-3 py-2.5 text-right align-top text-fg-2">{formatDuration(r.time_to_online_s)}</td>
            <td className="tabular hidden px-3 py-2.5 text-right align-top text-fg-2 md:table-cell">
              {formatDuration(r.queue_wait_s)}
            </td>
            <td className="tabular hidden px-3 py-2.5 text-right align-top text-fg-2 sm:table-cell">
              {formatDuration(r.duration_s)}
            </td>
            <td className="py-2.5 pr-4 text-right align-top text-muted">
              <Time iso={r.finished_at ?? r.deleted_at} now={now} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

const cell = 'bg-surface px-4 py-3.5'

export function RunnersPage() {
  const { data, isLoading, refetch } = useRunners()
  const now = useNow(1_000)

  const ss = data?.scale_set
  const s = data?.summary
  const header = (
    <PageHeader
      title="Runners"
      subtitle={
        ss?.name
          ? `Scale set ${ss.name}${ss.group ? ` · group ${ss.group}` : ''} · ephemeral VMs on Proxmox`
          : 'GitHub Actions scale-set runners on Proxmox'
      }
      actions={
        s?.updated_at ? (
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-muted">
            {s.session_up != null && (
              <StatusBadge
                status={s.session_up ? 'connected' : 'degraded'}
                label={s.session_up ? 'GitHub session up' : 'GitHub session down'}
                subtle
              />
            )}
            {s.version && (
              <Tag className="mono hidden sm:inline-flex" title="pve-scaleset controller version">
                {s.version}
              </Tag>
            )}
            <span>
              Updated <Time iso={s.updated_at} now={now} />
            </span>
          </span>
        ) : undefined
      }
    />
  )
  if (isLoading) {
    return (
      <>
        {header}
        <PageBody className="space-y-5">
          <Skeleton className="h-44" />
          <div className="grid gap-5 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
            <Skeleton className="h-64" />
            <Skeleton className="h-64" />
          </div>
        </PageBody>
      </>
    )
  }
  if (!data || data.problem || !s) {
    return (
      <>
        {header}
        <PageBody>
          <Panel>
            <UpstreamNotice upstream={data?.upstream} problem={data?.problem} onRetry={() => void refetch()} />
          </Panel>
        </PageBody>
      </>
    )
  }
  const st = data.stats
  return (
    <>
      {header}
      <PageBody className="space-y-5">
        <Panel className="overflow-hidden">
          <div className="grid lg:grid-cols-[minmax(0,1fr)_minmax(0,1.5fr)]">
            <div className="p-5">
              <CapacityMeter data={data} />
            </div>
            <div className="grid grid-cols-2 gap-px border-t border-border bg-border lg:border-t-0 lg:border-l">
              <Stat
                className={cell}
                label="Jobs waiting"
                value={st?.total_available_jobs ?? 0}
                hint={`${st?.total_running_jobs ?? 0} running`}
              />
              <Stat className={cell} label="Desired" value={s.desired ?? '—'} hint="target VM count" />
              <Stat
                className={cell}
                label="Time to online"
                value={formatDuration(s.tto_p50_s)}
                hint={s.tto_p95_s != null ? `p50 · p95 ${formatDuration(s.tto_p95_s)}` : 'p50'}
              />
              <Stat
                className={cell}
                label="Recent jobs passed"
                value={s.recent_total ? `${s.recent_success}/${s.recent_total}` : '—'}
                tone={s.recent_failed ? 'text-fail-ink' : undefined}
                hint={!s.recent_total ? 'no jobs yet' : s.recent_failed ? `${s.recent_failed} failed` : 'no failures'}
              />
            </div>
          </div>
        </Panel>
        <div className="grid gap-5 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
          <Panel title="Live runners" aside={`${data.runners.length} VM${data.runners.length === 1 ? '' : 's'}`}>
            <LiveRunners runners={data.runners} now={now} />
          </Panel>
          <Panel title="Time to online">
            <TtoChart
              runs={[
                ...data.runners
                  .filter((r) => r.time_to_online_s != null)
                  .map(
                    (r) => ({ name: r.name, vmid: r.vmid, time_to_online_s: r.time_to_online_s, result: null }) as RecentRun,
                  ),
                ...data.recent,
              ]}
              p50={s.tto_p50_s}
            />
          </Panel>
        </div>
        <Panel title="Recent runner VMs" aside="Each job gets a fresh VM, destroyed when the job ends">
          <RecentRuns runs={data.recent} now={now} />
        </Panel>
      </PageBody>
    </>
  )
}
