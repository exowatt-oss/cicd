/**
 * PR Reviewer — the self-hosted AI PR reviewer (gh-pr-reviewer, Wingman v2). Two tabs, kept in
 * `?tab=`: Overview (the reviewer at a glance: status, money, Graft routing, recent journeys)
 * and Details (everything: status strip, KPIs, breakdowns, the full review feed, how it works).
 */
import { useSearchParams } from 'react-router-dom'

import { usePrReviewerSummary } from '@/api/prReviewer'
import { RangeControl } from '@/components/analytics'
import { DetailsTab } from '@/components/prReviewer/DetailsTab'
import { HowItWorks } from '@/components/prReviewer/HowItWorks'
import { StaleNotice } from '@/components/prReviewer/LiveStrip'
import { OverviewTab } from '@/components/prReviewer/OverviewTab'
import { PageBody, PageHeader, Panel, Segmented, Skeleton, UpstreamNotice } from '@/components/ui'
import { cn } from '@/lib/format'
import { useRange } from '@/lib/range'
import { useNow } from '@/lib/useNow'

const RANGE = [
  { value: 7, label: '7 days' },
  { value: 30, label: '30 days' },
  { value: 90, label: '90 days' },
]

type Tab = 'overview' | 'details'

const TABS: { value: Tab; label: string }[] = [
  { value: 'overview', label: 'Overview' },
  { value: 'details', label: 'Details' },
]

/** The tab lives in `?tab=overview|details` (default overview); switching replaces the entry. */
function useTab(): [Tab, (t: Tab) => void] {
  const [sp, setSp] = useSearchParams()
  const tab: Tab = sp.get('tab') === 'details' ? 'details' : 'overview'
  const set = (t: Tab) => {
    const next = new URLSearchParams(sp)
    next.set('tab', t)
    setSp(next, { replace: true })
  }
  return [tab, set]
}

export function PrReviewerPage() {
  const [days, setDays] = useRange('days', [7, 30, 90], 30)
  const [tab, setTab] = useTab()
  const q = usePrReviewerSummary(days)
  const now = useNow(1000)
  const d = q.data
  const viewAll = () => {
    setTab('details')
    window.scrollTo?.({ top: 0 })
  }
  return (
    <>
      <PageHeader
        title="PR Reviewer"
        subtitle="Wingman v2 · self-hosted AI review of every human pull request"
        actions={
          <>
            <Segmented label="View" value={tab} options={TABS} onChange={setTab} />
            <span className="hidden h-4 w-px bg-border sm:block" aria-hidden />
            <RangeControl value={days} onChange={setDays} options={RANGE} />
          </>
        }
      />
      <PageBody className={cn('page-in space-y-5 transition-opacity', q.isPlaceholderData && 'opacity-70')}>
        {!d ? (
          <PageSkeleton />
        ) : !d.totals ? (
          <>
            <Panel>
              <UpstreamNotice
                upstream={d.upstream}
                problem={d.problem}
                onRetry={() => void q.refetch()}
                title={d.upstream.state === 'unconfigured' ? undefined : 'Reviewer API unavailable'}
              />
            </Panel>
            <HowItWorks d={d} />
          </>
        ) : (
          <>
            {d.stale && <StaleNotice d={d} now={now} />}
            {tab === 'overview' ? <OverviewTab d={d} now={now} onViewAll={viewAll} /> : <DetailsTab d={d} now={now} />}
          </>
        )}
      </PageBody>
    </>
  )
}

function PageSkeleton() {
  return (
    <div className="space-y-5" aria-busy="true">
      <Skeleton className="h-[120px] w-full rounded-[12px]" />
      <Skeleton className="h-[110px] w-full rounded-[10px]" />
      <Skeleton className="h-[300px] w-full rounded-[10px]" />
    </div>
  )
}
