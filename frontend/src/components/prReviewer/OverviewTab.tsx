/** The Overview tab: the reviewer at a glance, for people who don't run it. */
import type { PrReviewerSummaryOut } from '@/api/prReviewer'

import { ReviewsPerDay, SpendPerDay } from './Breakdowns'
import { Headline } from './Headline'
import { RecentJourneys } from './Journeys'
import { OverviewKpis } from './OverviewKpis'
import { RoutingPipeline } from './RoutingPipeline'

export function OverviewTab({ d, now, onViewAll }: { d: PrReviewerSummaryOut; now: number; onViewAll: () => void }) {
  return (
    <>
      <Headline d={d} now={now} />
      <OverviewKpis d={d} />
      <RoutingPipeline d={d} />
      <div className="grid min-w-0 gap-5 xl:grid-cols-2">
        <ReviewsPerDay d={d} title="Review volume" height={128} />
        <SpendPerDay d={d} title="Daily spend" height={128} />
      </div>
      <RecentJourneys now={now} onViewAll={onViewAll} />
    </>
  )
}
