import { count, hex12, ms, repoShortName } from '@/lib/mbs'
import { treeDepth } from '@/lib/mbsExplain'
import { FORGERIES, GREEN, HEADLINE_RUN, secs, TAMPER_SLIDE } from '@/lib/mbsStory'

import { BuildTree } from './BuildTree'
import type { DeckSlide } from './Deck'
import { BoxInputs, BoxKey, BoxOutput, BuiltThrice, CrossRepo, Figures, KindMap, MerkleDemo, Missing, OnceFlow, Origins, PushToGreen, RunHistory, SharedCi, StageBars, TestsAsBoxes, TestTime, TrustChecks, WeeklyCard, WhyTree } from './Explain'
import { SavingsBars } from './SavingsBars'
import { Term } from './Term'
import type { Explain } from './useExplain'
import type { StoryRun } from './useStoryRun'
import { BoxAnatomy, CheckChips, KnownStat, ProblemLanes, ReRunList, RerunCompare, ShipFlow, TamperCard } from './Visuals'

/** The forged twin of the featured run (same PR, same tree), linked from the tamper card. */
const FORGED_ID = Object.keys(FORGERIES)[0]

/** "PR #64: 47 s less waiting, and a deploy twice as fast." — clock time per stage; only what the numbers say. */
export function savedTitle(r: StoryRun): string {
  const view = r.view
  const who = r.v?.pr != null ? `PR #${r.v.pr}` : 'This run'
  if (!view?.total) return 'What one real change saved.'
  const dep = view.rows.find((x) => x.id === 'deploy')
  const fast = dep?.with && dep.without && dep.with.secs < dep.without.secs ? dep.without.secs / dep.with.secs : null
  const total = view.total.saved > 0 ? `${secs(view.total.saved)} less waiting` : 'no less waiting overall'
  const tail = fast && fast >= 1.8 ? `, and a deploy ${fast >= 1.95 ? 'twice' : `${fast.toFixed(1)}×`} as fast` : fast ? ', and a faster deploy' : ''
  return `${who}: ${total}${tail}.`
}

/** "44 min" for long spans (a headline), "8m 20s" below ten minutes. */
export function roughly(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—'
  return v >= 600 ? `${Math.round(v / 60)} min` : secs(v)
}

/**
 * The explainer: six chapters, one idea per slide. Numbers come from the featured run (PR #64), its
 * `/savings` (C9 + C10 `work`), the ledger and one real box; until they load the slides still read.
 */
export function explainerSlides(r: StoryRun, x: Explain): DeckSlide[] {
  const v = r.v
  const s = r.savings
  const view = r.view
  const nodes = v?.nodes ?? null
  const who = v?.pr != null ? `PR #${v.pr}` : 'This run'
  const repo = v ? repoShortName(v.repo) : 'the repo'
  const root = v ? `${hex12(v.pipeline_root)}… · ${v.signer}` : null
  const label = v ? `${count(v.nodes)} build steps in ${r.boxes.length} kinds` : 'Build steps grouped by kind'
  const seed = x.runs[0]
  const later = x.runs.slice(1).filter((p) => p.frontier > 0)
  const f = x.figures
  const w = x.work
  const loading = r.savingsLoading ? 'Loading…' : null
  // the "faster" headline: hypergoose PR #69's day-to-day push, when this server has it
  const h = x.headline
  const flat = x.groups.length ? x.groups.flatMap((g) => g.runs) : x.runs
  const hAt = h ? flat.findIndex((p) => p.id === h.id) : -1
  const green = GREEN[HEADLINE_RUN]

  const why: DeckSlide[] = [
    {
      id: 'problem',
      chapter: 'Why',
      name: 'Redo',
      title: 'Every PR re‑runs every check, and the deploy compiles it all again.',
      sub: 'Compile, build, test, lint, prove. Every time.',
      visual: <ProblemLanes s={s} tree={<BuildTree boxes={r.boxes} phase="work" label={`${label}, all re-running`} />} />,
    },
    {
      id: 'shared',
      chapter: 'Why',
      name: 'Shared CI',
      title: 'On shared CI, the work waits too.',
      sub: 'A queue, cold caches, one VM’s memory.',
      visual: <SharedCi />,
    },
    {
      id: 'thrice',
      chapter: 'Why',
      name: 'Three times',
      title: 'The same code gets built three times.',
      sub: 'By you, by the PR check, by the deploy.',
      visual: <BuiltThrice s={s} />,
    },
    {
      id: 'idea',
      chapter: 'Why',
      name: 'The idea',
      title: 'MBS: do the work once, anywhere. Prove it. Reuse it.',
      sub: 'For the PR check, every re‑run and the deploy.',
      visual: <OnceFlow />,
    },
    {
      id: 'trust',
      chapter: 'Why',
      name: 'Never trusted',
      title: 'The server never just trusts your laptop.',
      sub: 'It can re‑run any box. A forged one doesn’t match.',
      visual: (
        <>
          <TrustChecks />
          <TamperCard f={TAMPER_SLIDE} href={`/mbs/how-it-works?run=${FORGED_ID}`} i={3} />
        </>
      ),
    },
  ]

  const box: DeckSlide[] = [
    {
      id: 'kinds',
      chapter: 'A box',
      name: 'Boxes',
      title: (
        <>
          A build is {nodes ? count(nodes) : 'a thousand'} small steps. Each one is a <Term id="box">box</Term>.
        </>
      ),
      sub: r.boxes.some((b) => b.kind === 'test') ? `${r.boxes.length} kinds of box in one ${repo} run.` : `${r.boxes.length} kinds in one ${repo} run. Tests add two more.`,
      visual: <KindMap boxes={r.boxes} tests={x.tests} />,
    },
    {
      id: 'inputs',
      chapter: 'A box',
      name: 'Inputs',
      title: 'Zoom into one box: everything that goes in.',
      sub: 'Source, upstream outputs, toolchain, command.',
      visual: x.box ? <BoxInputs p={x.box} /> : <BoxAnatomy name="verus:bingo-core" fingerprint={TAMPER_SLIDE.key} output={TAMPER_SLIDE.rebuilt} outputText={TAMPER_SLIDE.rebuiltText} total={nodes} />,
    },
    {
      id: 'fingerprint',
      chapter: 'A box',
      name: 'Fingerprint',
      title: (
        <>
          All of it is hashed into one <Term id="fingerprint">fingerprint</Term>.
        </>
      ),
      sub: 'Same inputs, same fingerprint, on any machine.',
      visual: x.box ? <BoxKey p={x.box} /> : <Missing what="This server's ledger doesn't have the example box." />,
    },
    {
      id: 'output',
      chapter: 'A box',
      name: 'Output',
      title: 'Run it, and the output gets a hash too.',
      sub: (
        <>
          Fingerprint → output is one line in the <Term id="ledger">ledger</Term>.
        </>
      ),
      visual: x.box ? <BoxOutput p={x.box} t2Secs={x.boxSecs} pr={v?.pr} /> : <Missing what="This server's ledger doesn't have the example box." />,
    },
    {
      id: 'tests',
      chapter: 'A box',
      name: 'Tests',
      title: 'Tests are boxes too.',
      sub: 'New or changed tests re‑run on our machines. Unchanged ones come from the ledger.',
      visual: <TestsAsBoxes t={x.tests} work={x.testsWork} />,
    },
  ]

  const tree: DeckSlide[] = [
    {
      id: 'pair',
      chapter: 'The tree',
      name: 'Pairs',
      title: 'Two hashes combine into one.',
      sub: 'Hash A and hash B, together: a new hash.',
      visual: <MerkleDemo phase="pair" caption="Change either box and the combined hash changes." />,
    },
    {
      id: 'root',
      chapter: 'The tree',
      name: 'Root',
      title: (
        <>
          Keep pairing, and {nodes ? count(nodes) : 'all the'} boxes become one <Term id="root">root</Term>.
        </>
      ),
      sub: (
        <>
          {nodes ? `${treeDepth(nodes)} levels of pairs. ` : ''}That’s a <Term id="merkle">Merkle tree</Term>.
        </>
      ),
      visual: <MerkleDemo phase="root" caption={`8 boxes drawn; ${repo} has ${nodes ? count(nodes) : 'many more'}.`} />,
    },
    {
      id: 'change',
      chapter: 'The tree',
      name: 'One change',
      title: 'Change one box, and only its path to the root changes.',
      sub: v ? `${who} changed ${count(v.frontier)} of ${count(v.nodes)} boxes. The other ${count(v.hits)} kept their hashes.` : undefined,
      visual: (
        <MerkleDemo
          phase="change"
          caption={
            <span className="story-legend">
              <span className="inline-flex items-center gap-1.5">
                <span className="story-key story-part-mbs" aria-hidden /> changed
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="story-key story-key-same" aria-hidden /> same hash, reused
              </span>
            </span>
          }
        />
      ),
    },
    {
      id: 'sign',
      chapter: 'The tree',
      name: 'Sign',
      title: 'Sign the root: it says who submitted every box.',
      sub: (
        <>
          Signed with your SSH key, that root is the <Term id="token">golden token</Term>. Proof comes next.
        </>
      ),
      visual: <BuildTree boxes={r.boxes} phase="signed" showCounts={!!v} rootLabel={root} label={`${label}, hashed pairwise into one signed root`} />,
    },
    {
      id: 'why-tree',
      chapter: 'The tree',
      name: 'Why a tree',
      title: 'Why a tree, and not something simpler?',
      visual: <WhyTree fullMs={s?.full_rebuild?.t2_wall_ms} nodes={s?.full_rebuild?.nodes} />,
    },
  ]

  const check: DeckSlide[] = [
    {
      id: 'check',
      chapter: 'A real check',
      name: 'Server check',
      title: 'In seconds, the server checks who signed it and the tree, and looks every box up in the ledger.',
      sub: (
        <>
          Those are <Term id="tiers">T0 and T1</Term>.
        </>
      ),
      visual: (
        <>
          <BuildTree boxes={r.boxes} phase="checked" showCounts={!!v} rootLabel={root} label={`${label}: signature and tree verified, known boxes found in the ledger`} />
          {v && <KnownStat v={v} />}
          {v && <CheckChips v={v} />}
        </>
      ),
    },
    {
      id: 'rerun',
      chapter: 'A real check',
      name: 'Re-run new',
      title: (
        <>
          Only the new boxes re‑run, in a <Term id="sandbox">sandbox</Term> on our machines.
        </>
      ),
      sub: v ? (
        <>
          {count(v.frontier)} of {count(v.nodes)} were new{v.pr != null ? ` on PR #${v.pr}` : ''}: the <Term id="frontier">frontier</Term>.
        </>
      ) : undefined,
      visual: (
        <div className="grid min-w-0 grid-cols-1 gap-3">
          {v && <RerunCompare fresh={v.frontier} nodes={v.nodes} t2Ms={v.tiers?.t2_wall_ms} full={view?.reuse?.full ?? null} />}
          {r.reruns.length > 0 && <ReRunList items={r.reruns} limit={5} />}
        </div>
      ),
    },
    {
      id: 'ship',
      chapter: 'A real check',
      name: 'Ship',
      title: 'Accepted: the PR goes green, and the deploy installs that exact binary. No compile.',
      sub: v?.release ? `sha256 ${hex12(v.release.sha256)}…, the same bytes the sandbox checked.` : undefined,
      visual: v ? <ShipFlow v={v} s={s} /> : <BuildTree boxes={r.boxes} phase="done" label="Every box verified" />,
    },
  ]

  const faster: DeckSlide[] = [
    {
      id: 'first',
      chapter: 'Faster',
      name: 'First run',
      title: 'The first run does all the work, once.',
      sub: seed ? `${count(seed.frontier)} boxes in ${ms(seed.t2Ms)}. The ledger goes from 0 to ${count(seed.ledger ?? seed.frontier)}.` : undefined,
      visual: x.runs.length ? <RunHistory groups={x.groups.length ? x.groups : undefined} runs={x.runs} focus={0} /> : <Missing what={loading ?? 'No accepted runs yet.'} />,
    },
    {
      id: 'next',
      chapter: 'Faster',
      name: 'After that',
      title: h && hAt >= 0 ? `After that, only what changed re‑runs: ${count(h.frontier)} of ${count(h.nodes)} boxes, verified in ${ms(h.tiers?.total_ms)}.` : 'After that, only what changed re‑runs.',
      sub: h && hAt >= 0 ? `${repoShortName(h.repo)} PR #${h.pr}, a day‑to‑day push with tests. Each column: one accepted run.` : later.length ? `${[`${repo}: ${later.slice(-3).map((p) => count(p.frontier)).join(', ')}`, ...x.groups.slice(1).map((g) => `${repoShortName(g.repo)}: ${g.runs.map((p) => count(p.frontier)).join(' → ')}`)].join(' · ')} boxes re‑ran. Time depends on which boxes.` : undefined,
      visual: x.runs.length ? <RunHistory groups={x.groups.length ? x.groups : undefined} runs={x.runs} focus={hAt >= 0 ? hAt : null} /> : <Missing what={loading ?? 'No accepted runs yet.'} />,
    },
    {
      id: 'reuse',
      chapter: 'Faster',
      name: 'Reusable',
      title: x.crossDetail ? `How did ${x.crossDetail.from} verify ${x.crossDetail.repo}’s boxes? Same inputs, same fingerprint.` : 'Every verified box is reusable by any later PR, branch, developer or repo.',
      sub: 'A fingerprint covers a library’s source, deps, compiler and settings. Not the repo.',
      visual: x.crossDetail ? (
        <CrossRepo c={x.crossDetail} />
      ) : x.origins.length && v ? (
        <Origins items={x.origins} total={v.nodes} who={who} cross={x.cross} />
      ) : (
        <Missing what={loading ?? 'No ledger history for this run.'} />
      ),
    },
  ]

  const coldWho = w ? `From scratch, one ${repo} run is ${roughly(w.total.secs)} of machine work.` : 'From scratch, every box costs machine time.'
  const saved: DeckSlide[] = [
    {
      id: 'green',
      chapter: 'Time saved',
      name: 'Push to green',
      title: `Push to green: ${secs(green.with.secs)} with MBS, ${Math.round(green.without.lo / 60)}–${Math.round(green.without.hi / 60)} min on GitHub Actions.`,
      sub: `${green.repo} PR #${green.pr}, a day‑to‑day push. Clock time, e2e journeys included.`,
      visual: <PushToGreen g={green} />,
    },
    {
      id: 'cold',
      chapter: 'Time saved',
      name: 'From scratch',
      title: coldWho,
      sub: 'Every box once, as our sandbox timed it.',
      visual: w ? <StageBars view={w} mode="cold" /> : <Missing what={loading ?? 'This server does not report box timings yet.'} />,
    },
    {
      id: 'reused',
      chapter: 'Time saved',
      name: 'Reused',
      title: w ? `${who} re‑ran ${secs(w.total.rerunSecs)} of it. The ledger had the other ${Math.round(w.reused * 100)}%.` : 'A change re‑runs only part of it.',
      sub: 'Per stage: from scratch vs re‑ran.',
      visual: w ? (
        <>
          <StageBars view={w} mode="reuse" who={who} />
          {x.tests && x.testsWork && !w.stages.some((st) => st.id === 'tests') && <TestTime t={x.tests} work={x.testsWork} />}
        </>
      ) : (
        <Missing what={loading ?? 'This server does not report box timings yet.'} />
      ),
    },
    {
      id: 'three',
      chapter: 'Time saved',
      name: 'Three numbers',
      title:
        f.cold && f.warm && f.mbs
          ? `Without MBS: ${roughly(f.cold.secs)} from scratch, ${roughly(f.warm.secs)} on warm Roadrunner. With MBS: ${roughly(f.mbs.secs)}.`
          : 'Without MBS vs with it, in machine time.',
      sub: `Machine time for ${who}: compile, lint, proofs and the deploy.`,
      visual:
        f.cold || f.warm || f.mbs ? (
          <>
            <Figures f={f} />
            <ul className="story-notes">
              <li>Warm Roadrunner is already a best case: hot caches, no queue.</li>
              <li>* a median of other runs. Frontend checks run either way and are left out.</li>
            </ul>
          </>
        ) : (
          <Missing what={loading ?? 'Not enough recorded timings for this run.'} />
        ),
    },
    {
      id: 'saved',
      chapter: 'Time saved',
      name: 'Wait time',
      title: savedTitle(r),
      sub: 'Clock time per stage, not machine time.',
      visual: view && view.rows.length ? <SavingsBars view={view} /> : <Missing what={r.savingsLoading ? 'Loading Roadrunner timings…' : (view?.problem ?? 'No timings for this run.')} />,
    },
    {
      id: 'week',
      chapter: 'Time saved',
      name: 'Per week',
      title: x.weekly ? `About ${roughly(x.weekly.perWeek)} of deploy compiles avoided a week.` : 'Per week: an estimate, once there is history.',
      sub: 'An estimate. The formula is right there.',
      visual: x.weekly ? <WeeklyCard w={x.weekly} /> : <Missing what={loading ?? 'Not enough Roadrunner history to estimate a week.'} />,
    },
  ]

  return [...why, ...box, ...tree, ...check, ...faster, ...saved]
}
