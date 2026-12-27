import { useCallback, useEffect, useRef, useState } from 'react'

/** Copy text to the clipboard; falls back to a hidden textarea when the async API is unavailable. */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // fall through to the legacy path (http origins, denied permission)
  }
  try {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.setAttribute('readonly', '')
    ta.style.position = 'fixed'
    ta.style.opacity = '0'
    document.body.appendChild(ta)
    ta.select()
    const ok = document.execCommand('copy')
    ta.remove()
    return ok
  } catch {
    return false
  }
}

/** `[copied, copy]`: copied is 'ok' | 'fail' | null for ~1.6 s after a copy. */
export function useCopy(ms = 1_600) {
  const [state, setState] = useState<'ok' | 'fail' | null>(null)
  const timer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(timer.current), [])
  const copy = useCallback(
    async (text: string) => {
      const ok = await copyText(text)
      setState(ok ? 'ok' : 'fail')
      window.clearTimeout(timer.current)
      timer.current = window.setTimeout(() => setState(null), ms)
      return ok
    },
    [ms],
  )
  return [state, copy] as const
}

/** A boolean persisted in localStorage (e.g. "Hide intro"). */
export function useStoredFlag(key: string, initial = false) {
  const [v, setV] = useState<boolean>(() => {
    try {
      const s = localStorage.getItem(key)
      return s == null ? initial : s === '1'
    } catch {
      return initial
    }
  })
  const set = useCallback(
    (next: boolean) => {
      setV(next)
      try {
        localStorage.setItem(key, next ? '1' : '0')
      } catch {
        // private mode: keep it for this page only
      }
    },
    [key],
  )
  return [v, set] as const
}

/** True when the user asked the OS for less motion. */
export function useReducedMotion(): boolean {
  const q = '(prefers-reduced-motion: reduce)'
  const [r, setR] = useState(() => typeof window !== 'undefined' && !!window.matchMedia?.(q).matches)
  useEffect(() => {
    const m = window.matchMedia?.(q)
    if (!m) return
    const on = () => setR(m.matches)
    m.addEventListener?.('change', on)
    return () => m.removeEventListener?.('change', on)
  }, [])
  return r
}
