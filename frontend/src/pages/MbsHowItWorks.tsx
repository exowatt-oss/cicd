import { useCallback, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'

import { isNotFound, useMbsSubmission, useMbsSubmissions } from '@/api/mbs'
import { LoadError, MbsPage } from '@/components/mbs/common'
import { Deck } from '@/components/mbs/story/Deck'
import { explainerSlides } from '@/components/mbs/story/Slides'
import { GlossaryRow } from '@/components/mbs/story/Term'
import { useExplain } from '@/components/mbs/story/useExplain'
import { useStoryRun } from '@/components/mbs/story/useStoryRun'
import { RunPicker } from '@/components/mbs/story/RunPicker'
import { walkSlides } from '@/components/mbs/story/Walkthrough'
import '@/components/mbs/story/story.css'
import { Skeleton } from '@/components/ui'
import { slideIndex } from '@/lib/mbsExplain'
import { DECK_RUN, WALK_RUN } from '@/lib/mbsStory'

/**
 * MBS (Merkle Build Service) → How it works: a deck in six chapters (why, a box, the tree, a real
 * check, faster over time, time saved), then the same stages walked through with one real run
 * (CONTRACT-CHANGES C9, C10). `?slide=<id>` opens the deck on a slide; `?run=<id>` picks the walkthrough's run.
 */
export function MbsHowItWorksPage() {
  const [params, setParams] = useSearchParams()
  const [active, setActive] = useState<'slides' | 'walk'>('slides')
  // bingo PR #64 tells the story and hypergoose PR #69's day-to-day push opens the walkthrough; a server
  // without them (a fresh install) uses its latest accepted PR for both.
  const pilot = useMbsSubmission(DECK_RUN)
  const daily = useMbsSubmission(WALK_RUN)
  const recent = useMbsSubmissions({ limit: 50 })
  const latest = recent.data?.find((x) => x.state === 'accepted' && x.pr != null)?.id
  const deckId = (isNotFound(pilot.error) ? latest : undefined) ?? DECK_RUN
  const defaultId = (isNotFound(daily.error) ? latest : undefined) ?? WALK_RUN
  const featured = useStoryRun(deckId)
  const runId = params.get('run') || defaultId
  const picked = useStoryRun(runId)
  const pick = useCallback(
    (id: string) =>
      setParams(
        (p) => {
          const n = new URLSearchParams(p)
          if (id === defaultId) n.delete('run')
          else n.set('run', id)
          return n
        },
        { replace: true },
      ),
    [setParams, defaultId],
  )
  const walk = walkSlides(picked)
  const explain = useExplain(featured)
  const slides = explainerSlides(featured, explain)
  // read once: the deck opens on a linked slide, then keeps the URL in step as it moves
  const [initial] = useState(() => slideIndex(slides, params.get('slide')))
  const ids = useMemo(() => slides.map((x) => x.id).join(','), [slides])
  const onSlide = useCallback(
    (i: number) =>
      setParams(
        (p) => {
          const id = ids.split(',')[i]
          if ((p.get('slide') ?? '') === (i === 0 ? '' : id)) return p
          const n = new URLSearchParams(p)
          if (i === 0) n.delete('slide')
          else n.set('slide', id)
          return n
        },
        { replace: true },
      ),
    [setParams, ids],
  )
  return (
    <MbsPage>
      <div className="flex min-w-0 flex-col gap-10">
        <section aria-labelledby="hiw-title" className="flex min-w-0 flex-col gap-4">
          <div className="flex min-w-0 flex-wrap items-end justify-between gap-x-6 gap-y-1">
            <h2 id="hiw-title" className="text-[18px] font-semibold tracking-[-0.01em] text-fg">
              How MBS works
            </h2>
            <p className="text-[12.5px] text-muted">
              Use <kbd className="mono rounded border border-border-strong px-1 text-[11px]">←</kbd> <kbd className="mono rounded border border-border-strong px-1 text-[11px]">→</kbd> or swipe
            </p>
          </div>
          <Deck slides={slides} label="Slides: how MBS works" keys={active === 'slides'} onActivate={() => setActive('slides')} initial={initial} onIndex={onSlide} />
          <GlossaryRow />
        </section>

        <section aria-labelledby="hiw-walk" className="flex min-w-0 flex-col gap-4" id="walkthrough">
          <div className="flex min-w-0 flex-col gap-3">
            <div className="flex min-w-0 flex-wrap items-end justify-between gap-x-6 gap-y-1">
              <h2 id="hiw-walk" className="text-[18px] font-semibold tracking-[-0.01em] text-fg">
                Walk through a real run
              </h2>
              <p className="text-[12.5px] text-muted">Every number below comes from the run you pick.</p>
            </div>
            <RunPicker value={runId} onChange={pick} extra={explain.tests ? { id: explain.tests.id, label: `${explain.tests.repo}${explain.tests.pr != null ? ` #${explain.tests.pr}` : ''}`, note: 'Accepted, with tests' } : null} />
          </div>
          {picked.error ? (
            <LoadError error={picked.error} what="this run" onRetry={picked.refetch} />
          ) : walk.length ? (
            <Deck slides={walk} label="Steps of a real run" keys={active === 'walk'} onActivate={() => setActive('walk')} resetKey={runId} />
          ) : (
            <div className="story-deck p-8" aria-busy="true">
              <Skeleton className="h-8 w-2/3" />
              <Skeleton className="mt-6 h-64 w-full" />
            </div>
          )}
        </section>
      </div>
    </MbsPage>
  )
}
