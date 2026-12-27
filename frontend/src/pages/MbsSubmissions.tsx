import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { ChevronLeft, ChevronRight } from 'lucide-react'

import { useMbsMe, useMbsRepos, useMbsSubmissions } from '@/api/mbs'
import { LoadError, MbsPage } from '@/components/mbs/common'
import { SubmissionHead, SubmissionRow } from '@/components/mbs/SubmissionRow'
import { Button, Empty, Panel, Segmented, Skeleton } from '@/components/ui'
import { repoShortName } from '@/lib/mbs'
import { useNow } from '@/lib/useNow'

const PAGE = 25

const STATES = [
  { value: '', label: 'All' },
  { value: 'accepted', label: 'Accepted' },
  { value: 'rejected,error', label: 'Rejected' },
  { value: 'needs_frontier,needs_blobs,verifying', label: 'In progress' },
]

/** `/mbs/submissions` — every verification, newest first, filtered by repo and verdict. */
export function MbsSubmissionsPage() {
  const [sp, setSp] = useSearchParams()
  const repo = sp.get('repo') ?? ''
  const state = sp.get('state') ?? ''
  const me = useMbsMe()
  const login = me.data?.login ?? null
  // "Mine" is the default once we know who you are on GitHub; ?who=all shows everyone.
  const who = sp.get('who') ?? (login ? 'mine' : 'all')
  const signer = who === 'mine' && login ? login : null
  // Cursor stack: [] = newest page; each entry is the `before` of a later page.
  const [cursors, setCursors] = useState<string[]>([])
  const before = cursors[cursors.length - 1] ?? null
  const q = useMbsSubmissions({ repo: repo || null, state: state || null, signer, before, limit: PAGE, enabled: !me.isLoading })
  const repos = useMbsRepos()
  const now = useNow(15_000)

  const set = (k: string, v: string) => {
    const next = new URLSearchParams(sp)
    if (v) next.set(k, v)
    else next.delete(k)
    setSp(next, { replace: true })
    setCursors([])
  }

  const list = q.data ?? []
  const more = list.length >= PAGE

  return (
    <MbsPage>
      <div className="mb-4 flex min-w-0 flex-wrap items-end gap-x-4 gap-y-3">
        <label className="flex min-w-0 flex-col gap-1 text-[12px] text-muted">
          Repository
          <select className="mbs-select w-[14rem]" value={repo} onChange={(e) => set('repo', e.target.value)}>
            <option value="">All repositories</option>
            {(repos.data ?? []).map((r) => (
              <option key={r.repo} value={r.repo}>
                {repoShortName(r.repo)}
              </option>
            ))}
          </select>
        </label>
        {login && (
          <div className="flex min-w-0 flex-col gap-1 text-[12px] text-muted">
            <span>Signed by</span>
            <Segmented
              label="Signed by"
              value={who === 'mine' ? 'mine' : 'all'}
              onChange={(v) => set('who', v === 'mine' ? '' : 'all')}
              options={[
                { value: 'mine', label: `Mine (@${login})` },
                { value: 'all', label: 'Everyone' },
              ]}
            />
          </div>
        )}
        <div className="flex min-w-0 flex-col gap-1 text-[12px] text-muted">
          <span id="mbs-state-label">Verdict</span>
          <Segmented label="Verdict" value={state} onChange={(v) => set('state', v)} options={STATES} className="max-w-full flex-wrap" />
        </div>
      </div>

      {q.isError ? (
        <LoadError error={q.error} what="submissions" onRetry={() => void q.refetch()} />
      ) : (
        <Panel
          title={signer ? 'My submissions' : 'Submissions'}
          aside={cursors.length ? <span>Page {cursors.length + 1}</span> : <span>Newest first</span>}
        >
          {q.isPending ? (
            <div className="space-y-2 p-4">
              {Array.from({ length: 6 }, (_, i) => (
                <Skeleton key={i} className="h-10 w-full" />
              ))}
            </div>
          ) : list.length ? (
            <>
              <SubmissionHead />
              <div className="divide-y divide-row">
                {list.map((s) => (
                  <SubmissionRow key={s.id} s={s} now={now} />
                ))}
              </div>
            </>
          ) : (
            <Empty>
              {signer && !repo && !state ? (
                <>
                  You have no submissions yet.{' '}
                  <button type="button" className="text-fg underline-offset-2 hover:underline" onClick={() => set('who', 'all')}>
                    Show everyone’s
                  </button>
                </>
              ) : repo || state || signer ? (
                'No submissions match these filters.'
              ) : (
                'No submissions yet.'
              )}
            </Empty>
          )}
          {(cursors.length > 0 || more) && (
            <div className="flex items-center justify-between gap-2 border-t border-border px-4 py-2.5">
              <Button disabled={!cursors.length} onClick={() => setCursors((c) => c.slice(0, -1))}>
                <ChevronLeft className="h-3.5 w-3.5" aria-hidden />
                Newer
              </Button>
              <Button disabled={!more} onClick={() => setCursors((c) => [...c, list[list.length - 1].created_at])}>
                Older
                <ChevronRight className="h-3.5 w-3.5" aria-hidden />
              </Button>
            </div>
          )}
        </Panel>
      )}
    </MbsPage>
  )
}
