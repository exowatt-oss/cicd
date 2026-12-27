import { CircleCheck, CircleMinus, CircleX, Circle, LoaderCircle, Workflow } from 'lucide-react'

import { useMbsProgress, type MbsProgress, type MbsStageId, type MbsStageState } from '@/api/mbs'
import { ExtLink, Panel, Skeleton } from '@/components/ui'
import { cn } from '@/lib/format'
import { count, etaLabel, ms } from '@/lib/mbs'
import { useNow } from '@/lib/useNow'

const LABEL: Record<MbsStageId, [string, string]> = {
  t0a: ['T0a', 'Token, signature and PR checks'],
  t1: ['T1', 'Ledger lookup of every node'],
  t0b: ['T0b', 'Frontier bundle re-derived from the head tree'],
  upload: ['Upload', 'Frontier outputs to the content store'],
  t2: ['T2', 'New nodes re-run in the jailed verifier'],
  ledger: ['Ledger', 'Accepted nodes appended and the tree head signed'],
}

const MARK: Record<MbsStageState, { icon: typeof Circle; cls: string; word: string }> = {
  done: { icon: CircleCheck, cls: 'text-ok', word: 'done' },
  active: { icon: LoaderCircle, cls: 'spin text-run', word: 'running' },
  pending: { icon: Circle, cls: 'text-idle', word: 'waiting' },
  failed: { icon: CircleX, cls: 'text-fail', word: 'rejected here' },
  skipped: { icon: CircleMinus, cls: 'text-idle', word: 'skipped' },
}

const JOB: Record<string, string> = { queued: 'Queued', running: 'Running', done: 'Finished', failed: 'Failed' }

/** Ticks the server's elapsed numbers forward between polls. */
function useTicking(p: MbsProgress | undefined, updatedAt: number) {
  const now = useNow(1_000)
  const drift = p && !p.terminal ? Math.max(0, now - updatedAt) : 0
  return (v: number | null | undefined) => (v == null ? null : v + drift)
}

/**
 * Where an in-flight verification is: the six stages with their times, then T2 — job state, a
 * time-based bar against the estimate (the verifier reports nodes only when it finishes) and the
 * nodes expected to take longest.
 */
export function LiveProgress({ id, state }: { id: string; state: string }) {
  const q = useMbsProgress(id, state)
  const p = q.data
  const tick = useTicking(p, q.dataUpdatedAt)
  if (q.isError) return null
  if (!p) {
    return (
      <Panel title="Progress">
        <div className="p-4">
          <Skeleton className="h-16 w-full" />
        </div>
      </Panel>
    )
  }
  const t2 = p.t2
  const t2Elapsed = t2 ? tick(t2.elapsed_ms) : null
  const eta = t2?.est_ms != null && t2Elapsed != null ? Math.max(0, t2.est_ms - t2Elapsed) : t2?.eta_ms ?? null
  const etaText = etaLabel(t2?.est_ms, t2Elapsed) ?? (eta != null && eta > 0 ? `≈ ${ms(eta)} left` : null)
  const frac = t2?.est_ms && t2Elapsed != null ? Math.min(0.97, t2Elapsed / t2.est_ms) : null

  return (
    <Panel
      title="Progress"
      aside={
        <span className="inline-flex items-center gap-1.5" aria-live="off">
          {!p.terminal && (
            <span className="relative inline-flex h-2 w-2" aria-hidden>
              <span className="breathe absolute inset-0 rounded-full bg-run" />
            </span>
          )}
          <span className="tabular">{ms(tick(p.elapsed_ms))}</span> elapsed
        </span>
      }
    >
      <ol className="grid grid-cols-3 gap-x-2 gap-y-3 px-4 pt-4 pb-3 sm:grid-cols-6" aria-label="Stages">
        {p.stages.map((s) => {
          const m = MARK[s.state]
          const [label, what] = LABEL[s.id]
          const t = s.state === 'active' && s.id === 't2' ? t2Elapsed : s.ms
          return (
            <li key={s.id} className="flex min-w-0 items-start gap-2" title={what}>
              <m.icon className={cn('mt-px h-4 w-4 shrink-0', m.cls)} aria-hidden />
              <span className="min-w-0">
                <span className={cn('block text-[12.5px] font-medium', s.state === 'pending' || s.state === 'skipped' ? 'text-muted' : 'text-fg')}>
                  {label}
                </span>
                <span className="tabular block text-[12px] text-subtle">
                  {t != null ? ms(t) : m.word}
                  <span className="sr-only"> {m.word}</span>
                </span>
              </span>
            </li>
          )
        })}
      </ol>

      {t2 && (
        <div className="border-t border-border px-4 py-3.5">
          <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-[12.5px]">
            <span className="font-medium text-fg">T2</span>
            <span className="text-fg-2">
              {count(t2.total)} node{t2.total === 1 ? '' : 's'} · {t2.parallel} in parallel
            </span>
            {t2.job && (
              <span className="text-muted">
                {JOB[t2.job] ?? t2.job}
                {t2.attempt && t2.attempt > 1 ? ` · attempt ${t2.attempt}` : ''}
              </span>
            )}
            {t2.pipeline?.url && (
              <ExtLink href={t2.pipeline.url} className="ml-auto inline-flex items-center gap-1 text-[12px]">
                <Workflow className="h-3.5 w-3.5" aria-hidden />
                Pipeline #{t2.pipeline.number}
              </ExtLink>
            )}
          </div>

          {t2.done != null ? (
            <NodeBar ok={t2.ok ?? 0} failed={t2.failed ?? 0} total={t2.total} />
          ) : (
            <div className="mt-2.5">
              <div
                className="relative h-2 w-full overflow-hidden rounded-full bg-track-strong"
                role="progressbar"
                aria-label="T2 time against the estimate"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={frac != null ? Math.round(frac * 100) : undefined}
              >
                {frac != null ? (
                  <span className="absolute inset-y-0 left-0 rounded-full bg-run transition-[width] duration-1000 ease-linear" style={{ width: `${Math.max(2, frac * 100)}%` }} />
                ) : (
                  <span className="mbs-indeterminate absolute inset-y-0 w-1/4 rounded-full bg-run" />
                )}
              </div>
              <div className="tabular mt-1.5 flex flex-wrap justify-between gap-x-3 text-[12px] text-muted">
                <span>{t2Elapsed != null ? `${ms(t2Elapsed)} in T2` : t2.job === 'queued' ? 'Waiting for a verifier' : 'Starting'}</span>
                {etaText && (
                  <span title="Estimated from your local node timings; the verifier reports nodes only when it finishes">{etaText}</span>
                )}
              </div>
            </div>
          )}

          {t2.expected_slowest.length > 0 && (
            <div className="mt-3">
              <div className="mb-1 text-[12px] text-muted">{p.terminal ? 'Slowest nodes' : 'Expected slowest (your local times)'}</div>
              <ul className="space-y-0.5">
                {t2.expected_slowest.map((n, i) => (
                  <li key={`${n.name}-${i}`} className="flex min-w-0 items-center gap-3 text-[12.5px]">
                    <span className="mono min-w-0 flex-1 truncate text-fg-2" title={n.name}>
                      {n.name}
                    </span>
                    <span className="tabular shrink-0 text-muted">{ms(n.secs * 1000)}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </Panel>
  )
}

function NodeBar({ ok, failed, total }: { ok: number; failed: number; total: number }) {
  return (
    <div className="mt-2.5">
      <div className="flex h-2 w-full gap-[2px] overflow-hidden rounded-full bg-track-strong" role="img" aria-label={`${ok} reproduced, ${failed} did not, of ${total}`}>
        {ok > 0 && <span className="h-full bg-ok" style={{ flex: `${ok} 1 0px` }} />}
        {failed > 0 && <span className="h-full min-w-[4px] bg-fail" style={{ flex: `${failed} 1 0px` }} />}
        {total - ok - failed > 0 && <span className="h-full" style={{ flex: `${total - ok - failed} 1 0px` }} />}
      </div>
      <div className="tabular mt-1.5 text-[12px] text-muted">
        {count(ok)} reproduced{failed ? ` · ${count(failed)} did not` : ''} · {count(total)} total
      </div>
    </div>
  )
}
