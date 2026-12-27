/** The Details tab: everything, for whoever runs the reviewer. */
import type { PrReviewerSummaryOut } from '@/api/prReviewer'
import { HistoryNote } from '@/components/analytics'
import { Panel } from '@/components/ui'
import { formatAbsolute, formatRelative } from '@/lib/format'
import { plural } from '@/lib/prReviewer'

import { ByModel, ByRepo, ReviewsPerDay, SkipReasons, SpendPerDay, TopRepos } from './Breakdowns'
import { DetailKpis } from './DetailKpis'
import { HowItWorks } from './HowItWorks'
import { LiveStrip } from './LiveStrip'
import { ReviewsFeed } from './ReviewsFeed'

export function DetailsTab({ d, now }: { d: PrReviewerSummaryOut; now: number }) {
  return (
    <>
      <LiveStrip d={d} now={now} />
      <DetailKpis d={d} />
      <div className="grid min-w-0 gap-5 xl:grid-cols-2">
        <ReviewsPerDay d={d} />
        <SpendPerDay d={d} />
      </div>
      <div className="grid min-w-0 gap-5 xl:grid-cols-2">
        <Panel title="Skipped, by reason" aside={<span className="tabular">{plural(d.totals!.skipped_total, 'PR')}</span>}>
          <SkipReasons d={d} />
        </Panel>
        <Panel title="Top repositories by spend" aside={<span className="tabular">{plural(d.by_repo.length, 'repo')}</span>}>
          <TopRepos d={d} />
        </Panel>
      </div>
      <ReviewsFeed d={d} now={now} />
      <div className="grid min-w-0 items-start gap-5 xl:grid-cols-[minmax(0,1.45fr)_minmax(0,1fr)]">
        {/* the model breakdown sits under the table so the two columns stay level */}
        <div className="min-w-0 space-y-5">
          <ByRepo d={d} now={now} />
          {d.by_model?.length ? (
            <Panel title="Spend by model" aside={<span className="tabular">{plural(d.by_model.length, 'model')}</span>}>
              <ByModel d={d} />
            </Panel>
          ) : null}
        </div>
        <HowItWorks d={d} />
      </div>
      <HistoryNote>
        From the reviewer's stats API, read server-side and cached for about 45 seconds
        {d.generated_at ? (
          <>
            ; generated <span title={formatAbsolute(d.generated_at)}>{formatRelative(d.generated_at, now)}</span>
          </>
        ) : null}
        . Money is what the LLM gateway billed; the Copilot figure is an estimate.
      </HistoryNote>
    </>
  )
}
