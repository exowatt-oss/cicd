import { useEffect, useReducer, useRef, type ReactNode } from 'react'
import { ArrowLeft, ArrowRight } from 'lucide-react'

import { cn } from '@/lib/format'
import { chaptersOf } from '@/lib/mbsExplain'
import { deckReducer, keyDir, swipeDir } from '@/lib/mbsStory'

export interface DeckSlide {
  id: string
  /** Short name for the progress dots ("The tree"). */
  name: string
  /** The one sentence the slide says. */
  title: ReactNode
  /** Optional second line, a few words. */
  sub?: ReactNode
  visual: ReactNode
  /** Slides with the same chapter are grouped in the progress bar ("Why", "A box"…). */
  chapter?: string
}

/**
 * A slide deck in the page: ←/→ (when this deck is the active one), swipe, progress dots and
 * prev/next buttons. Slides enter from the side they come from; reduced motion just swaps them.
 */
export function Deck({
  slides,
  label,
  keys,
  onActivate,
  resetKey,
  toolbar,
  className,
  onIndex,
  initial = 0,
}: {
  slides: DeckSlide[]
  label: string
  /** Arrow keys drive this deck (only one deck on the page listens at a time). */
  keys: boolean
  onActivate?: () => void
  /** Changing it jumps back to the first slide (a new run picked). */
  resetKey?: string
  toolbar?: ReactNode
  className?: string
  onIndex?: (i: number) => void
  /** The slide to open on (a `?slide=` link); later changes of `resetKey` go back to the first. */
  initial?: number
}) {
  const n = slides.length
  const [s, dispatch] = useReducer(deckReducer(n), { index: Math.max(0, Math.min(initial, n - 1)), dir: 0 })
  const index = Math.min(s.index, n - 1)
  const slide = slides[index]
  const start = useRef<{ x: number; y: number } | null>(null)
  const firstKey = useRef(resetKey)
  const chapters = chaptersOf(slides)
  const grouped = slides.some((x) => x.chapter)

  useEffect(() => {
    if (firstKey.current === resetKey) return
    firstKey.current = resetKey
    dispatch({ type: 'reset' })
  }, [resetKey])

  useEffect(() => {
    onIndex?.(index)
  }, [index, onIndex])

  useEffect(() => {
    if (!keys) return
    const on = (e: KeyboardEvent) => {
      const d = keyDir(e)
      if (!d) return
      e.preventDefault()
      dispatch({ type: d > 0 ? 'next' : 'prev' })
    }
    window.addEventListener('keydown', on)
    return () => window.removeEventListener('keydown', on)
  }, [keys])

  return (
    <section
      aria-roledescription="carousel"
      aria-label={label}
      className={cn('story-deck min-w-0', className)}
      onPointerDownCapture={onActivate}
      onFocusCapture={onActivate}
      data-active={keys || undefined}
    >
      {toolbar}
      <div
        className="story-stage"
        onPointerDown={(e) => {
          if (e.pointerType === 'mouse') return
          start.current = { x: e.clientX, y: e.clientY }
        }}
        onPointerUp={(e) => {
          const st = start.current
          start.current = null
          if (!st) return
          const d = swipeDir(e.clientX - st.x, e.clientY - st.y)
          if (d) dispatch({ type: d > 0 ? 'next' : 'prev' })
        }}
        onPointerCancel={() => (start.current = null)}
      >
        <div
          key={`${resetKey ?? ''}:${slide.id}`}
          className="story-slide"
          data-dir={s.dir}
          role="group"
          aria-roledescription="slide"
          aria-label={`${index + 1} of ${n}: ${slide.name}`}
        >
          <div className="story-copy">
            <p className="story-num tabular" aria-hidden>
              {String(index + 1).padStart(2, '0')}
              <span> / {String(n).padStart(2, '0')}</span>
              {slide.chapter && <span className="story-num-chapter"> · {slide.chapter}</span>}
            </p>
            <h3 className="story-title">{slide.title}</h3>
            {slide.sub && <p className="story-sub">{slide.sub}</p>}
          </div>
          <div className="story-visual">{slide.visual}</div>
        </div>
      </div>
      <div className="story-nav">
        {grouped ? (
          <ol className="story-chapters" aria-label="Slides">
            {chapters.map((ch) => {
              const here = index >= ch.start && index < ch.start + ch.count
              return (
                <li key={`${ch.name}-${ch.start}`} className="story-chapter" data-current={here || undefined} style={{ ['--n' as string]: ch.count }}>
                  <button type="button" className="story-chapter-name" aria-label={`${ch.name}: go to its first slide`} onClick={() => dispatch({ type: 'go', index: ch.start })}>
                    {ch.name}
                  </button>
                  <ol className="story-chapter-dots">
                    {slides.slice(ch.start, ch.start + ch.count).map((sl, j) => {
                      const i = ch.start + j
                      return (
                        <li key={sl.id}>
                          <button
                            type="button"
                            className="story-dot story-dot-thin"
                            aria-label={`${i + 1}. ${sl.name}`}
                            aria-current={i === index ? 'step' : undefined}
                            data-done={i < index || undefined}
                            onClick={() => dispatch({ type: 'go', index: i })}
                          />
                        </li>
                      )
                    })}
                  </ol>
                </li>
              )
            })}
          </ol>
        ) : (
          <ol className="story-dots" aria-label="Slides">
            {slides.map((sl, i) => (
              <li key={sl.id}>
                <button
                  type="button"
                  className="story-dot"
                  aria-label={`${i + 1}. ${sl.name}`}
                  aria-current={i === index ? 'step' : undefined}
                  data-done={i < index || undefined}
                  onClick={() => dispatch({ type: 'go', index: i })}
                >
                  <span className="story-dot-name">{sl.name}</span>
                </button>
              </li>
            ))}
          </ol>
        )}
        <p className="sr-only" aria-live="polite">
          {`Slide ${index + 1} of ${n}: ${slide.name}`}
        </p>
        <div className="story-arrows">
          <button type="button" className="story-arrow" aria-label="Previous slide" disabled={index === 0} onClick={() => dispatch({ type: 'prev' })}>
            <ArrowLeft className="h-4 w-4" aria-hidden />
          </button>
          <button type="button" className="story-arrow" data-primary aria-label="Next slide" disabled={index === n - 1} onClick={() => dispatch({ type: 'next' })}>
            <ArrowRight className="h-4 w-4" aria-hidden />
          </button>
        </div>
      </div>
    </section>
  )
}
