import { useMemo } from 'react'

import { useMbsLogHeads, useMbsNode, useMbsSavings, useMbsSubmission, useMbsSubmissionNodes, useMbsSubmissions, type MbsSubmission, type MbsSubmissionSummary } from '@/api/mbs'
import { repoShortName } from '@/lib/mbs'
import {
  boxParts,
  crossReuse,
  FEATURED_BOX,
  originView,
  repoRuns,
  runHistory,
  stageWork,
  testBoxes,
  threeFigures,
  weekly,
  type BoxParts,
  type CrossReuse,
  type OriginView,
  type RepoRuns,
  type RunPoint,
  type TestBoxes,
  type ThreeFigures,
  type Weekly,
  type WorkView,
} from '@/lib/mbsExplain'
import { HEADLINE_RUN } from '@/lib/mbsStory'

import type { StoryRun } from './useStoryRun'

export interface Explain {
  /** The box the slides zoom into (null: not in this server's ledger). */
  box: BoxParts | null
  /** That box's T2 seconds in the featured run, when the run re-ran it. */
  boxSecs: number | null
  /** The featured repo's accepted runs, oldest first. */
  runs: RunPoint[]
  /** Every repo's accepted runs (the featured repo first). */
  groups: RepoRuns[]
  work: WorkView | null
  origins: OriginView[]
  /** Another repo's first run that reused this repo's boxes. */
  cross: { repo: string; from: string; boxes: number; nodes: number } | null
  /** That run, box by box: what was reused and what re-ran. */
  crossDetail: CrossReuse | null
  /** The newest accepted run with test boxes, and its machine time by stage. */
  tests: TestBoxes | null
  testsWork: WorkView | null
  figures: ThreeFigures
  weekly: Weekly | null
  /** The "faster over time" headline run (hypergoose PR #69's day-to-day push), when this server has it. */
  headline: MbsSubmission | null
}

const newest = (list: MbsSubmissionSummary[], f: (s: MbsSubmissionSummary) => boolean) =>
  list.filter((s) => s.state === 'accepted' && !s.demo && f(s)).sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))[0]

/** Everything the chapters draw besides the featured run itself; each part degrades to null on its own. */
export function useExplain(r: StoryRun): Explain {
  const node = useMbsNode(FEATURED_BOX)
  const subs = useMbsSubmissions({ limit: 200 })
  const heads = useMbsLogHeads(200)
  const repo = r.v?.repo ?? ''
  const same = (a: string, b: string) => a.toLowerCase() === b.toLowerCase()
  // the earliest accepted run of another repo: did it start from this repo's boxes?
  const other = useMemo(
    () =>
      (subs.data ?? [])
        .filter((s) => s.state === 'accepted' && repo && !same(s.repo, repo) && s.hits > 0 && !s.demo)
        .sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at))[0],
    [subs.data, repo],
  )
  const otherSav = useMbsSavings(other?.id)
  const otherNodes = useMbsSubmissionNodes(other?.id, other?.state)
  // the runs that may carry test boxes: the newest accepted run of the second repo, of this repo, and overall
  const cands = useMemo(() => {
    const list = subs.data ?? []
    const ids = [other ? newest(list, (s) => same(s.repo, other.repo))?.id : undefined, repo ? newest(list, (s) => same(s.repo, repo))?.id : undefined, newest(list, () => true)?.id]
    return [...new Set(ids.filter((x): x is string => !!x))]
  }, [subs.data, other, repo])
  const c0 = useMbsSubmission(cands[0])
  const c1 = useMbsSubmission(cands[1])
  const c2 = useMbsSubmission(cands[2])
  const testRun = [c0.data, c1.data, c2.data].find((v) => v?.tests?.runs?.length)
  const testNodes = useMbsSubmissionNodes(testRun?.id, testRun?.state)
  const testSav = useMbsSavings(testRun?.id)
  const head = useMbsSubmission(HEADLINE_RUN)
  const headline = head.data?.state === 'accepted' ? head.data : null
  return useMemo(() => {
    const box = boxParts(node.data)
    const mine = box ? r.nodes?.find((n) => box.key.startsWith(n.k) && n.st !== 'hit') : undefined
    let cross: Explain['cross'] = null
    if (other && otherSav.data?.work) {
      const borrowed = originView(otherSav.data.work, other).filter((o) => o.otherRepo)
      const n = borrowed.reduce((a, o) => a + o.boxes, 0)
      if (n > 0) cross = { repo: repoShortName(other.repo), from: [...new Set(borrowed.map((o) => repoShortName(o.repo)))].join(', '), boxes: n, nodes: other.nodes }
    }
    const tw = stageWork(testSav.data?.work)
    return {
      box,
      boxSecs: mine?.secs ?? null,
      runs: repo ? runHistory(subs.data, heads.data, repo) : [],
      groups: repo ? repoRuns(subs.data, heads.data, repo) : [],
      work: stageWork(r.savings?.work),
      origins: r.v ? originView(r.savings?.work, r.v) : [],
      cross,
      crossDetail: cross ? crossReuse(otherNodes.data?.nodes, otherSav.data?.work, other) : null,
      tests: testBoxes(testRun, testNodes.data?.nodes),
      testsWork: tw?.stages.some((s) => s.id === 'tests') ? tw : null,
      figures: threeFigures(r.v, r.savings),
      weekly: weekly(r.savings),
      headline,
    }
  }, [headline, node.data, r.nodes, r.v, r.savings, subs.data, heads.data, repo, other, otherSav.data, otherNodes.data, testRun, testNodes.data, testSav.data])
}
