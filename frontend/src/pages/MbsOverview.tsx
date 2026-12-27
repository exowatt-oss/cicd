import { Link } from 'react-router-dom'
import { ArrowRight } from 'lucide-react'

import { useMbsOverview, useMbsRepos, useMbsSetup } from '@/api/mbs'
import { DemoBadge, LoadError, MbsPage } from '@/components/mbs/common'
import { KeysCard, OptedInRepos } from '@/components/mbs/Overview'
import { GetStarted, PipelineStrip, StatChips, StatChipsSkeleton } from '@/components/mbs/Start'
import { SubmissionHead, SubmissionRow } from '@/components/mbs/SubmissionRow'
import { TryIt } from '@/components/mbs/TryIt'
import { Empty, Panel, Skeleton } from '@/components/ui'
import { useNow } from '@/lib/useNow'

/**
 * `/mbs` — the pipeline strip, the numbers as chips, then two columns of tight cards: recent
 * verifications and Try it on the left; Get started, keys and repos on the right. On phones the
 * cards stack with Get started first.
 */
export function MbsOverviewPage() {
  const o = useMbsOverview()
  const repos = useMbsRepos()
  const setup = useMbsSetup()
  const now = useNow(15_000)
  const submitted = !!setup.data?.steps.find((s) => s.id === 'submit')?.done
  const recent = o.data?.recent ?? []

  return (
    <MbsPage actions={o.data?.demo ? <DemoBadge /> : undefined}>
      <div className="space-y-4">
        <PipelineStrip collapsedByDefault={submitted} />

        {o.isLoading ? (
          <StatChipsSkeleton />
        ) : o.isError ? (
          <LoadError error={o.error} what="the ledger" onRetry={() => void o.refetch()} />
        ) : o.data ? (
          <StatChips o={o.data} now={now} />
        ) : null}

        <div className="flex min-w-0 flex-col gap-4 pt-1 lg:grid lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)] lg:items-start lg:gap-5">
          <div className="contents lg:block lg:space-y-5">
            <Panel
              className="order-2"
              title="Recent verifications"
              aside={
                <Link to="/mbs/submissions" className="inline-flex items-center gap-1 text-fg-2 hover:text-fg">
                  All <ArrowRight className="h-3.5 w-3.5" aria-hidden />
                </Link>
              }
            >
              {o.isLoading ? (
                <div className="space-y-2 p-4">
                  {Array.from({ length: 4 }, (_, i) => (
                    <Skeleton key={i} className="h-10 w-full" />
                  ))}
                </div>
              ) : recent.length ? (
                <>
                  <SubmissionHead />
                  <div className="divide-y divide-row">
                    {recent.slice(0, 6).map((s, i) => (
                      <SubmissionRow key={s.id} s={s} now={now} className="rise-in" style={{ animationDelay: `${i * 25}ms` }} />
                    ))}
                  </div>
                </>
              ) : (
                <Empty>
                  No verifications yet — the first <code className="mono text-[12px]">mbs submit</code> lands here.
                </Empty>
              )}
            </Panel>

            <Panel
              className="order-3"
              title="Try it"
              aside={<span title="Runs the real T0 and T1 checks on a 62-node sample and replays T2 from recorded timings. Nothing is recorded.">Demo · nothing recorded</span>}
            >
              <div className="px-4 py-4">
                <TryIt />
              </div>
            </Panel>
          </div>

          <div className="contents lg:block lg:space-y-5">
            <GetStarted className="order-1" setup={setup.data} loading={setup.isLoading} />
            <KeysCard className="order-4" />
            <OptedInRepos className="order-5" repos={repos.data} loading={repos.isLoading} />
          </div>
        </div>
      </div>
    </MbsPage>
  )
}
