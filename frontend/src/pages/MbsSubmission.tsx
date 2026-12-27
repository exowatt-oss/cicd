import { useNavigate, useParams } from 'react-router-dom'
import { GitPullRequest, Workflow } from 'lucide-react'

import { isTerminal, useMbsSubmission, useMbsSubmissionNodes, type MbsSubmission } from '@/api/mbs'
import { BarList } from '@/components/charts'
import { DemoBadge, HexChip, LoadError, MbsPage, NodesBar, VerdictBadge } from '@/components/mbs/common'
import { FrontierTable, InclusionCheck, RejectPanel, ReleasePanel, TestsPanel } from '@/components/mbs/Detail'
import { FrontierMap } from '@/components/mbs/FrontierMap'
import { LiveProgress } from '@/components/mbs/Live'
import { Pipeline } from '@/components/mbs/Pipeline'
import { TierTimeline } from '@/components/mbs/TierTimeline'
import { RepoGlyph } from '@/components/run'
import { Button, ExtLink, Meta, MetaRow, Panel, Skeleton, Time } from '@/components/ui'
import { formatAbsolute } from '@/lib/format'
import { commitUrl, count, detailNotes, liveStations, ms, prUrl, refLabel, repoShortName, stationsFor, testsProof } from '@/lib/mbs'
import { describeStatus } from '@/lib/status'
import { useNow } from '@/lib/useNow'

function headline(v: MbsSubmission): string {
  const total = v.tiers?.total_ms
  if (v.state === 'accepted') {
    return v.frontier
      ? `Accepted${total ? ` in ${ms(total)}` : ''}: ${count(v.frontier)} new node${v.frontier === 1 ? '' : 's'} re-run, ${count(v.hits)} from the ledger`
      : `Accepted${total ? ` in ${ms(total)}` : ''}: every node came from the ledger, nothing re-ran`
  }
  if (v.state === 'rejected' || v.state === 'error')
    return `${v.state === 'error' ? 'Errored' : 'Rejected'} at ${v.reject?.tier ?? '?'}: ${v.reject?.title ?? v.reject?.code ?? 'unknown'}`
  if (v.state === 'verifying') return `Verifying: T2 is re-running ${count(v.frontier)} new node${v.frontier === 1 ? '' : 's'}`
  if (v.state === 'needs_blobs') return 'Waiting for the frontier uploads'
  if (v.state === 'needs_frontier') return 'Waiting for the frontier bundle'
  return v.state
}

/** `/mbs/submissions/:id` — one verification: verdict, tiers, frontier map, proof, artifact. */
export function MbsSubmissionPage() {
  const { id } = useParams()
  const q = useMbsSubmission(id)
  const v = q.data
  const nodes = useMbsSubmissionNodes(id, v?.state)
  const nav = useNavigate()
  const now = useNow(isTerminal(v?.state) ? 60_000 : 1_000)

  const crumbs = [
    { label: 'MBS', to: '/mbs' },
    { label: 'Submissions', to: '/mbs/submissions' },
    { label: v ? `${repoShortName(v.repo)} ${refLabel(v)}` : 'Submission' },
  ]
  const pr = v ? prUrl(v.repo, v.pr) : null

  if (q.isError) {
    return (
      <MbsPage crumbs={crumbs} tabs={false}>
        <LoadError error={q.error} what="this submission" onRetry={() => void q.refetch()} />
      </MbsPage>
    )
  }
  if (!v) {
    return (
      <MbsPage crumbs={crumbs} tabs={false}>
        <div className="space-y-4">
          <Skeleton className="h-36 w-full" />
          <Skeleton className="h-28 w-full" />
          <Skeleton className="h-64 w-full" />
        </div>
      </MbsPage>
    )
  }

  const live = !isTerminal(v.state)
  const rail = live ? liveStations(v.state) : null
  const states = rail ? rail.states : stationsFor(v)
  const failAt = states.indexOf('fail')
  const stop = rail ? rail.at : failAt >= 0 ? failAt : Math.max(0, states.lastIndexOf('ok'))
  const status = v.status?.state ? describeStatus(v.status.state) : null
  const mapNodes = nodes.data?.nodes ?? []

  return (
    <MbsPage
      crumbs={crumbs}
      tabs={false}
      actions={
        <>
          {v.demo && <DemoBadge />}
          {pr && (
            <Button href={pr}>
              <GitPullRequest className="h-3.5 w-3.5" aria-hidden />
              PR #{v.pr}
            </Button>
          )}
          {v.woodpecker?.url && (
            <Button href={v.woodpecker.url}>
              <Workflow className="h-3.5 w-3.5" aria-hidden />
              T2 pipeline #{v.woodpecker.number}
            </Button>
          )}
        </>
      }
    >
      <div className="space-y-5">
        <Panel>
          <div className="px-4 pt-4 pb-5 sm:px-5">
            <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2">
              <RepoGlyph repo={v.repo} size="lg" />
              {/* below sm the meter wraps under the headline instead of squeezing it */}
              <div className="min-w-0 flex-1 basis-[calc(100%-3.25rem)] sm:basis-0">
                <div className="flex min-w-0 flex-wrap items-center gap-x-2.5 gap-y-1">
                  <h1 className="text-[17px] font-semibold tracking-[-0.01em] text-fg">
                    {repoShortName(v.repo)} <span className="tabular text-fg-2">{refLabel(v)}</span>
                  </h1>
                  <VerdictBadge state={v.state} />
                </div>
                <p className="mt-0.5 text-[13px] text-fg-2">{headline(v)}</p>
              </div>
              <NodesBar hits={v.hits} frontier={v.frontier} wide className="max-sm:pl-[3.25rem]" />
            </div>

            <div className="mt-6">
              <Pipeline
                mode="replay"
                states={states}
                progress={stop / 7}
                done={!live}
                notes={detailNotes(v)}
                zones={false}
                label="Where this verification got to"
              />
            </div>
          </div>
          <div className="grid min-w-0 gap-x-8 gap-y-2 border-t border-border px-4 py-4 sm:px-5 lg:grid-cols-2">
            <Meta>
              <MetaRow label="Head">
                <ExtLink href={commitUrl(v.repo, v.head)} className="mono text-[12.5px]">
                  {v.head.slice(0, 12)}
                </ExtLink>
              </MetaRow>
              <MetaRow label="Signed by">{v.signer}</MetaRow>
              <MetaRow label="Base">
                <code className="mono text-[12.5px]">{v.base_ref}</code>
                <span className="text-muted"> at </span>
                <code className="mono text-[12.5px]">{v.base_commit.slice(0, 7)}</code>
              </MetaRow>
              <MetaRow label="Tree">
                <code className="mono text-[12.5px]">{v.tree.slice(0, 12)}</code>
              </MetaRow>
            </Meta>
            <Meta>
              <MetaRow label="Pipeline root">{v.pipeline_root ? <HexChip value={v.pipeline_root} label="pipeline root" /> : '—'}</MetaRow>
              <MetaRow label="Check">
                {v.status && status ? (
                  <span className="inline-flex min-w-0 flex-wrap items-center gap-x-2">
                    <code className="mono text-[12.5px]">{v.status.context}</code>
                    {v.status.url ? (
                      <ExtLink href={v.status.url} className="text-[12.5px]">
                        {status.label}
                      </ExtLink>
                    ) : (
                      <span>{status.label}</span>
                    )}
                  </span>
                ) : (
                  <span className="text-muted">not posted yet</span>
                )}
              </MetaRow>
              <MetaRow label="Submitted">
                <span title={formatAbsolute(v.created_at)}>
                  <Time iso={v.created_at} now={now} />
                </span>
              </MetaRow>
              <MetaRow label="Upload">{v.upload_bytes ? `${(v.upload_bytes / 1e6).toFixed(1)} MB of frontier outputs` : 'nothing to upload'}</MetaRow>
            </Meta>
          </div>
        </Panel>

        <RejectPanel v={v} />

        {live && <LiveProgress id={v.id} state={v.state} />}

        <Panel title="Tier timeline">
          <div className="px-4 py-4">
            <TierTimeline tiers={v.tiers} reject={v.reject} />
          </div>
        </Panel>

        {v.tests && (
          <Panel title="Tests" aside={<span>{testsProof(v.tests)}</span>}>
            <TestsPanel v={v} />
          </Panel>
        )}

        <Panel
          title="DAG frontier map"
          aside={<span>{count(v.nodes)} nodes, grouped by kind</span>}
        >
          <div className="px-4 py-4">
            {nodes.isLoading ? (
              <Skeleton className="h-48 w-full" />
            ) : nodes.isError ? (
              <p className="text-[13px] text-muted">The node list could not be loaded.</p>
            ) : mapNodes.length ? (
              <>
                <FrontierMap
                  nodes={mapNodes}
                  kinds={nodes.data?.kinds}
                  onOpen={(n) => nav(`/mbs/ledger?key=${encodeURIComponent(n.k)}`)}
                />
                <div className="mt-5 border-t border-border pt-4">
                  <h3 className="mb-2 text-[12px] font-medium text-fg">Nodes that were not ledger hits</h3>
                  <FrontierTable nodes={mapNodes} />
                </div>
              </>
            ) : (
              <p className="text-[13px] text-muted">
                {v.state === 'rejected' ? 'Rejected before the node list was checked; there is nothing to map.' : 'No nodes yet.'}
              </p>
            )}
          </div>
        </Panel>

        <div className="grid min-w-0 gap-5 lg:grid-cols-2">
          <Panel title="Slowest T2 nodes" aside={<span>verify latency = the slowest node</span>}>
            <div className="px-4 py-4">
              {v.slowest?.length ? (
                <BarList
                  ariaLabel="Slowest re-executed nodes"
                  items={v.slowest.slice(0, 10).map((s, i) => ({
                    key: `${s.name}-${i}`,
                    label: <span className="mono text-[12.5px]">{s.name}</span>,
                    title: s.name,
                    sub: s.kind,
                    value: s.secs,
                    display: ms(s.secs * 1000),
                  }))}
                />
              ) : (
                <p className="text-[13px] text-muted">{live ? 'Known when T2 finishes.' : 'Nothing was re-executed.'}</p>
              )}
            </div>
          </Panel>
          <div className="min-w-0 space-y-5">
            <Panel title="Release artifact">
              <ReleasePanel v={v} />
            </Panel>
            <Panel title="Ledger inclusion" aside={v.sth ? <span>tree head at acceptance</span> : undefined}>
              {v.state === 'accepted' ? (
                <InclusionCheck v={v} nodes={nodes.data?.nodes ?? []} />
              ) : (
                <p className="px-4 py-4 text-[13px] text-muted">
                  {live ? 'Nodes join the ledger when the verification is accepted.' : 'Rejected nodes never join the ledger.'}
                </p>
              )}
            </Panel>
          </div>
        </div>
      </div>
    </MbsPage>
  )
}
