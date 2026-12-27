import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

import { GLOSSARY, type TermId } from '@/lib/mbsExplain'

/**
 * A word with a "?" that opens its plain definition (the glossary). Click or tap toggles it; Escape,
 * a click elsewhere, scrolling or resizing closes it. The card is fixed-positioned in a portal so the
 * deck's clipping never cuts it off, and it stays inside the viewport on a phone.
 */
export function Term({ id, children }: { id: TermId; children?: ReactNode }) {
  const g = GLOSSARY[id]
  const [open, setOpen] = useState(false)
  const [pos, setPos] = useState<{ top: number; left: number; width: number } | null>(null)
  const btn = useRef<HTMLButtonElement>(null)
  const card = useRef<HTMLSpanElement>(null)
  const pid = useId()

  useLayoutEffect(() => {
    if (!open || !btn.current) return
    const r = btn.current.getBoundingClientRect()
    const vw = window.innerWidth || 1024
    const width = Math.min(280, vw - 24)
    const left = Math.max(12, Math.min(r.left + r.width / 2 - width / 2, vw - width - 12))
    setPos({ top: r.bottom + 8, left, width })
  }, [open])

  useEffect(() => {
    if (!open) return
    const close = () => setOpen(false)
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false)
        btn.current?.focus()
      }
    }
    const onDown = (e: PointerEvent) => {
      const t = e.target as Node
      if (btn.current?.contains(t) || card.current?.contains(t)) return
      setOpen(false)
    }
    window.addEventListener('keydown', onKey)
    window.addEventListener('pointerdown', onDown, true)
    window.addEventListener('scroll', close, true)
    window.addEventListener('resize', close)
    return () => {
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('pointerdown', onDown, true)
      window.removeEventListener('scroll', close, true)
      window.removeEventListener('resize', close)
    }
  }, [open])

  return (
    <>
      <button
        ref={btn}
        type="button"
        className="story-term"
        aria-expanded={open}
        aria-controls={open ? pid : undefined}
        aria-label={`${typeof children === 'string' ? children : g.term}: what is this?`}
        onClick={() => setOpen((o) => !o)}
      >
        {children ?? g.term.toLowerCase()}
        <span className="story-term-q" aria-hidden>
          ?
        </span>
      </button>
      {open &&
        createPortal(
          <span
            ref={card}
            id={pid}
            role="dialog"
            aria-label={g.term}
            className="story-pop"
            style={pos ? { top: pos.top, left: pos.left, width: pos.width } : { visibility: 'hidden' }}
          >
            <span className="story-pop-term">{g.term}</span>
            <span className="story-pop-def">{g.def}</span>
          </span>,
          document.body,
        )}
    </>
  )
}

/** Every glossary term in one row of chips (under the deck). */
export function GlossaryRow() {
  return (
    <p className="story-glossary">
      <span className="story-glossary-label">Words used here</span>
      {(Object.keys(GLOSSARY) as TermId[]).map((id) => (
        <Term key={id} id={id}>
          {GLOSSARY[id].term}
        </Term>
      ))}
    </p>
  )
}
