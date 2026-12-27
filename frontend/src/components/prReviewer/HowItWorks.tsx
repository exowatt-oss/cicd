/** Who gets reviewed, by what, how to opt out and how to re-run: shown even when the API is down. */
import type { PrReviewerSummaryOut } from '@/api/prReviewer'
import { ExtLink, Panel } from '@/components/ui'
import { isPlaceholderOrg, modelLabel } from '@/lib/prReviewer'

import { Code, REVIEWER_APP, REVIEWER_DOCS, REVIEWER_REPO, Section } from './shared'

const DEFAULT_ORGS = ['Exowatt-Labs', 'Exowatt-EMS', 'Exowatt-PhysicalAI']

/** "A", "A and B", "A, B and C", each org in the strong weight. */
function OrgList({ orgs }: { orgs: string[] }) {
  return (
    <>
      {orgs.map((o, i) => (
        <span key={o}>
          {i > 0 && (i === orgs.length - 1 ? ' and ' : ', ')}
          <span className="font-medium text-fg">{o}</span>
        </span>
      ))}
    </>
  )
}

export function HowItWorks({ d }: { d: PrReviewerSummaryOut }) {
  // Placeholder orgs (listed, nothing installed) are not reviewed, so they are not named here.
  const covered = d.orgs.filter((o) => !isPlaceholderOrg(o)).map((o) => o.org)
  const orgs = covered.length ? covered : DEFAULT_ORGS
  // A legacy single-model reviewer says so; anything else (including no answer) is Wingman v2.
  const legacy = d.engine?.name === 'sol_prod'
  const stagger = d.engine?.kv_stagger_s ?? 1.5
  return (
    <Panel
      title="How it works"
      aside={
        <>
          <ExtLink href={REVIEWER_DOCS} className="text-muted">
            Docs
          </ExtLink>
          <ExtLink href={REVIEWER_REPO} className="text-muted">
            Repository
          </ExtLink>
          <ExtLink href={REVIEWER_APP} className="text-muted">
            Reviewer app
          </ExtLink>
        </>
      }
    >
      <div className="space-y-4 px-4 py-4 text-[13px] leading-5 text-pretty text-fg-2">
        <p>
          Every pull request a person opens in <OrgList orgs={orgs} /> is reviewed by{' '}
          {legacy ? (
            <span className="font-medium text-fg">{modelLabel(d.model, d.effort)}</span>
          ) : (
            <span className="font-medium text-fg">{d.engine?.label || 'Wingman v2 (A57)'}</span>
          )}{' '}
          after a 5-minute settle wait from the last push, open or ready for review. Each review ends with its own cost line.
        </p>
        {!legacy && (
          <Section title="Engine">
            A silent Graft v2 L14 router on the reviewer's CPU reads each diff chunk and sends it to a fast lane (
            {modelLabel('terra')}), a balanced lane ({modelLabel('sol')}), or a parallel specialist squad: code-first
            Sol-medium workers, each starting {stagger}&nbsp;s apart so they share the KV cache, plus a parallel Luna-medium
            second pass. Every lane uses a lean findings-only prompt. When the router is unsure or offline, the chunk falls
            back to the Sol lanes.
          </Section>
        )}
        <Section title="Rounds and re-runs">
          <ul className="space-y-1.5">
            <li>Up to 2 automatic full reviews per PR; round 2 posts only new findings.</li>
            <li>
              On demand: comment <Code>@exowatt-pr-reviewer review</Code> or <Code>/review</Code>, up to 2 runs per PR in
              24 hours.
            </li>
            <li>No size cap: a large diff is split into chunks and merged into one review.</li>
          </ul>
        </Section>
        <Section title="Opt out">
          <ul className="space-y-1.5">
            <li>
              One PR: the label <Code>no-ai-review</Code>, or <Code>[skip review]</Code> in the title.
            </li>
            <li>
              A whole repo: the topic <Code>no-ai-review</Code>, or <Code wrap>.github/exowatt-pr-reviewer.yml</Code> with{' '}
              <Code>enabled: false</Code> on the default branch.
            </li>
          </ul>
        </Section>
        <Section title="Skipped or held">
          Skipped: bot authors (except delegated deploy-bot <Code>front-door</Code> PRs), drafts, lockfile-only or unchanged
          diffs, and new pushes after the 2 automatic rounds (max rounds). Cancelled when the PR is merged, closed or
          superseded mid-review. Held by the monthly budget guard: new full reviews at 90% of the cap, every review at 99%.
        </Section>
      </div>
    </Panel>
  )
}
