import { useCallback, useEffect, useState } from 'react'

import { BACKRONYMS, pickBackronym, readLastBackronym, writeLastBackronym, type Backronym } from '@/lib/lmnop'

/**
 * One expansion per visit, never the one shown last time (remembered in localStorage),
 * and a reroll that never repeats the current one. Uses the bundled list, so it renders
 * instantly and works with the API down.
 */
export function useBackronym(): { index: number; backronym: Backronym; total: number; reroll: () => void } {
  const [index, setIndex] = useState(() => pickBackronym(BACKRONYMS.length, readLastBackronym()))
  useEffect(() => {
    writeLastBackronym(index)
  }, [index])
  const reroll = useCallback(() => setIndex((i) => pickBackronym(BACKRONYMS.length, i)), [])
  return { index, backronym: BACKRONYMS[index], total: BACKRONYMS.length, reroll }
}
