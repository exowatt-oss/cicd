import { useMemo } from 'react'

import { useMbsProgress, useMbsSavings, useMbsSubmission, useMbsSubmissionNodes, type MbsNode, type MbsProgress, type MbsSavings, type MbsSubmission } from '@/api/mbs'
import { kindBoxes, measuredBoxes, reRuns, savingsView, type KindBox, type ReRun, type SavingsView } from '@/lib/mbsStory'

export interface StoryRun {
  id: string
  v: MbsSubmission | undefined
  nodes: MbsNode[] | undefined
  progress: MbsProgress | undefined
  savings: MbsSavings | null | undefined
  boxes: KindBox[]
  reruns: ReRun[]
  view: SavingsView | null
  loading: boolean
  savingsLoading: boolean
  error: unknown
  refetch: () => void
}

/** One submission with everything the story draws from it (detail, nodes, progress, savings). */
export function useStoryRun(id: string): StoryRun {
  const d = useMbsSubmission(id)
  const v = d.data
  const n = useMbsSubmissionNodes(v ? id : undefined, v?.state)
  const p = useMbsProgress(v ? id : undefined, v?.state)
  const s = useMbsSavings(v ? id : undefined)
  const nodes = n.data?.nodes
  const kinds = n.data?.kinds
  const boxes = useMemo(() => (nodes?.length ? kindBoxes(nodes, kinds) : measuredBoxes()), [nodes, kinds])
  const reruns = useMemo(() => reRuns(nodes), [nodes])
  const view = useMemo(() => (v ? savingsView(v, s.data, p.data) : null), [v, s.data, p.data])
  return {
    id,
    v,
    nodes,
    progress: p.data,
    savings: s.data,
    boxes,
    reruns,
    view,
    loading: d.isLoading,
    savingsLoading: s.isLoading,
    error: d.error,
    refetch: () => void d.refetch(),
  }
}
