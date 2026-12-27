import { ExternalLink, GitCommitHorizontal, KeyRound, Upload } from 'lucide-react'
import { Link } from 'react-router-dom'

import { CmdChip, VerdictBadge } from '@/components/mbs/common'
import { bytes, count, hex12, ms, repoShortName } from '@/lib/mbs'
import { stageWork, testBoxes, testsLine } from '@/lib/mbsExplain'
import { FORGERIES, GREEN, secs, SLOW_T2, verifySecs } from '@/lib/mbsStory'

import { BuildTree } from './BuildTree'
import type { DeckSlide } from './Deck'
import { PushToGreen, StageBars } from './Explain'
import { SavingsBars } from './SavingsBars'
import { savedTitle } from './Slides'
import type { StoryRun } from './useStoryRun'
import { CheckChips, Facts, KnownStat, ReRunList, RerunCompare, ShipFlow, TamperCard } from './Visuals'

// ----------------------------------------------------------------- steps

/** The same stages as the slides, filled with one real run. */
export function walkSlides(r: StoryRun): DeckSlide[] {
  const v = r.v
  if (!v) return []
  const repo = repoShortName(v.repo)
  const where = v.pr != null ? `PR #${v.pr}` : `${v.ref ?? v.base_ref}`
  const ok = v.state === 'accepted'
  const rejected = v.state === 'rejected' || v.state === 'error'
  const root = `${hex12(v.pipeline_root)}… · ${v.signer}`
  const forged = FORGERIES[v.id]
  const bad = r.reruns.find((x) => x.st === 'mismatch' || x.st === 'error')
  const label = `${count(v.nodes)} build steps in ${r.boxes.length} kinds`
  const t2 = v.tiers?.t2_wall_ms
  const view = r.view
  const tests = testBoxes(v, r.nodes)
  const listsRerun = tests?.runs.filter((x) => x.list === 't2').length ?? 0
  const work = stageWork(r.savings?.work)
  // the wait-time bars when both stages compare; otherwise the run's machine time per stage (MEASURED)
  const waits = !!view?.total
  const green = ok ? GREEN[v.id] : undefined
  const slow = SLOW_T2[v.id]
  const steps: DeckSlide[] = [
    {
      id: 'recorded',
      name: 'Recorded',
      title: `${v.signer} recorded ${count(v.nodes)} build steps of ${repo} on their machine.`,
      sub: `${where}, commit ${v.head.slice(0, 7)}.`,
      visual: (
        <>
          <BuildTree boxes={r.boxes} phase="boxes" showCounts label={`${label}, one box per kind`} />
          <Facts
            items={[
              [<span className="inline-flex items-center gap-1"><GitCommitHorizontal className="h-3.5 w-3.5" aria-hidden /> Head</span>, <code className="mono">{v.head.slice(0, 12)}</code>],
              ['Base', <code className="mono">{`${v.base_ref} @ ${v.base_commit.slice(0, 7)}`}</code>],
            ]}
          />
        </>
      ),
    },
    {
      id: 'signed',
      name: 'Signed',
      title: `One root hash for all ${count(v.nodes)}, signed with ${v.signer}’s SSH key.`,
      sub: 'The signature says who submitted it. The proof is next: a ledger hit or a re‑run.',
      visual: (
        <>
          <BuildTree boxes={r.boxes} phase="signed" showCounts rootLabel={root} label={`${label}, hashed into root ${hex12(v.pipeline_root)}, signed by ${v.signer}`} />
          <Facts
            items={[
              [<span className="inline-flex items-center gap-1"><KeyRound className="h-3.5 w-3.5" aria-hidden /> Root</span>, <code className="mono">{hex12(v.pipeline_root)}</code>],
              ['Signer', v.signer],
              [<span className="inline-flex items-center gap-1"><Upload className="h-3.5 w-3.5" aria-hidden /> Uploaded</span>, `${bytes(v.upload_bytes)} of new outputs`],
            ]}
          />
        </>
      ),
    },
    {
      id: 'checked',
      name: 'Checked',
      title: `Checked in seconds: ${count(v.hits)} boxes already in the ledger, ${count(v.frontier)} new.`,
      visual: (
        <>
          <BuildTree boxes={r.boxes} phase="checked" showCounts rootLabel={root} label={`${label}: ${count(v.hits)} known, ${count(v.frontier)} new`} />
          <KnownStat v={v} />
          <CheckChips v={v} />
        </>
      ),
    },
    {
      id: 'rerun',
      name: 'Re‑ran',
      title: bad
        ? `${bad.name} did not reproduce.`
        : `${count(v.frontier)} new ${v.frontier === 1 ? 'box' : 'boxes'} re‑ran in a sandbox in ${ms(t2)}.`,
      sub: bad ? `${count(r.reruns.filter((x) => x.st === 'ok').length)} other new boxes matched.` : slow ? `Not normal: ${slow}` : r.progress?.t2?.parallel ? `${r.progress.t2.parallel} at a time on our build machines.` : undefined,
      visual: (
        <div className="flex min-w-0 flex-col gap-3">
          <ReRunList items={r.reruns} limit={6} />
          {tests && (
            <p className="text-[12.5px] text-muted">
              Tests <span className="tabular font-semibold text-fg">{count(tests.passed)}/{count(tests.expected)}</span>:{' '}
              {[tests.rerun ? `${count(tests.rerun)} test ${tests.rerun === 1 ? 'box' : 'boxes'} re‑ran` : '', tests.ledger ? `${count(tests.ledger)} from the ledger` : '', listsRerun ? `${count(listsRerun)} test ${listsRerun === 1 ? 'list' : 'lists'} re‑ran` : '', tests.listsLedger ? `${count(tests.listsLedger)} test ${tests.listsLedger === 1 ? 'list' : 'lists'} from the ledger` : ''].filter(Boolean).join(' · ')}.
            </p>
          )}
          {forged ? <TamperCard f={forged} i={1} /> : <RerunCompare fresh={v.frontier} nodes={v.nodes} t2Ms={t2} full={view?.reuse?.full ?? null} />}
        </div>
      ),
    },
    {
      id: 'verdict',
      name: 'Verdict',
      title: ok ? `Accepted. mbs/verify is green${v.pr != null ? ` on PR #${v.pr}` : ''}.` : rejected ? `Rejected: ${v.reject?.title ?? v.reject?.code ?? 'it did not verify'}.` : 'Not finished yet.',
      sub: ok ? `${count(v.nodes)} nodes · ${count(v.hits)} ledger · ${count(v.frontier)} re-run${tests ? ` · ${testsLine(tests)}` : ''}.` : v.reject ? `${v.reject.tier} · ${v.reject.code}` : undefined,
      visual: (
        <div className="flex min-w-0 flex-col gap-3">
          <BuildTree boxes={r.boxes} phase={ok ? 'done' : rejected ? 'rejected' : 'rerun'} showCounts rootLabel={root} label={ok ? `${label}, all verified` : `${label}, one box did not reproduce`} />
          {v.reject?.fix && (
            <div className="story-card min-w-0 !py-3" data-tone="fail">
              <p className="text-[12.5px] text-fg-2">{v.reject.fix}</p>
              {v.reject.cmd && <CmdChip cmd={v.reject.cmd} className="mt-2" />}
            </div>
          )}
          <p className="flex flex-wrap items-center gap-2 text-[12.5px] text-muted">
            <VerdictBadge state={v.state} />
            <Link to={`/mbs/submissions/${v.id}`} className="inline-flex items-center gap-1 hover:text-fg hover:underline">
              Open submission {v.id.slice(0, 8)}
            </Link>
            {v.woodpecker?.url && (
              <a href={v.woodpecker.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 hover:text-fg hover:underline">
                T2 pipeline #{v.woodpecker.number} <ExternalLink className="h-3 w-3" aria-hidden />
              </a>
            )}
          </p>
        </div>
      ),
    },
    {
      id: 'deploy',
      name: 'Deploy',
      title: ok
        ? r.savings?.deploy.this && r.savings.deploy.pulled
          ? `The deploy installed ${hex12(v.release?.sha256)}… in ${secs(r.savings.deploy.this.secs)}. No compile.`
          : v.release
            ? `Verified binary ${hex12(v.release.sha256)}… is stored for this tree.`
            : 'Accepted, with no release binary.'
        : 'Nothing shipped from this run.',
      sub: ok && v.release ? `${bytes(v.release.size)}, stored by git tree ${v.tree.slice(0, 7)}.` : undefined,
      visual: <ShipFlow v={v} s={r.savings} />,
    },
    {
      id: 'saved',
      name: 'Time saved',
      title: green
        ? `Push to green in ${secs(green.with.secs)}. GitHub Actions with e2e: ${secs(green.without.lo)}–${secs(green.without.hi)}.`
        : ok ? (waits || !work ? savedTitle(r) : `${count(v.frontier)} boxes re‑ran: ${secs(work.total.rerunSecs)} of ${secs(work.total.secs)} machine time.`) : `Caught after ${secs(verifySecs(v))} on our machines. Nothing shipped.`,
      sub: green
        ? 'Clock time from the push, both measured.'
        : ok ? (waits || !work ? 'How long each stage took, without MBS vs with it.' : `Machine time per stage. The whole check took ${ms(v.tiers?.total_ms)}${slow ? ', slowed by a T2 bug since fixed' : ''}.`) : 'A rejected run saves nothing; it stops a bad one.',
      visual: green ? (
        <PushToGreen g={green} />
      ) : ok && waits && view ? (
          <SavingsBars view={view} />
        ) : ok && work ? (
          <StageBars view={work} mode="reuse" who={v.pr != null ? `PR #${v.pr}` : undefined} />
        ) : ok && view?.rows.length ? (
          <SavingsBars view={view} />
        ) : forged ? (
          <TamperCard f={forged} />
        ) : (
          <p className="text-[13px] text-muted">{r.savingsLoading ? 'Loading Roadrunner timings…' : ok ? (view?.problem ?? 'No Roadrunner timings for this run.') : 'The rejected result never reached the PR check or a deploy.'}</p>
        ),
    },
  ]
  return steps
}
