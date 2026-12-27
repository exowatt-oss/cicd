import { useState, type FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight, CircleCheck, CircleX, LoaderCircle, Search, ShieldCheck } from 'lucide-react'

import { fetchProof, isNotFound, useMbsLeaves, useMbsLog, useMbsLogHeads, useMbsNode, type MbsLedgerNode, type MbsLogHead } from '@/api/mbs'
import { CopyButton, HexChip, LoadError, MbsPage, ToneBadge } from '@/components/mbs/common'
import { RepoGlyph } from '@/components/run'
import { Button, Empty, Meta, MetaRow, Panel, Skeleton, Time } from '@/components/ui'
import { cn, formatAbsolute } from '@/lib/format'
import { count, hex12, refLabel, repoShortName } from '@/lib/mbs'
import { verifyLogProof, type InclusionResult } from '@/lib/mbsMerkle'
import { useNow } from '@/lib/useNow'

const PAGE = 50

function Heads({ heads, now }: { heads: MbsLogHead[]; now: number }) {
  const sorted = [...heads].sort((a, b) => b.size - a.size)
  return (
    <ol className="divide-y divide-row">
      {sorted.map((h, i) => {
        const prev = sorted[i + 1]
        return (
          <li key={h.size} className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 px-4 py-2.5 sm:grid-cols-[4.5rem_3.5rem_minmax(0,1fr)_auto]">
            <span className="tabular text-[13px] font-medium text-fg">{count(h.size)}</span>
            <span className={cn('tabular text-[12px]', prev ? 'text-ok-ink' : 'text-subtle')}>{prev ? `+${count(h.size - prev.size)}` : 'first'}</span>
            <HexChip value={h.root} label="root" />
            <span className="text-right text-[12px] text-muted" title={formatAbsolute(h.timestamp)}>
              <Time iso={h.timestamp} now={now} />
            </span>
          </li>
        )
      })}
    </ol>
  )
}

function Leaves({ size }: { size: number }) {
  const lastPage = Math.max(0, Math.ceil(size / PAGE) - 1)
  const [page, setPage] = useState<number | null>(null)
  const p = page ?? lastPage
  const q = useMbsLeaves(p * PAGE, PAGE)
  const rows = [...(q.data ?? [])].reverse()
  const from = p * PAGE
  const to = Math.min(size, (p + 1) * PAGE) - 1
  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2">
        <span className="tabular text-[12px] text-muted">
          Leaves #{count(from)}–#{count(to)} of {count(size)}, newest first
        </span>
        <span className="flex items-center gap-1">
          <Button variant="ghost" title="Newest" disabled={p === lastPage} onClick={() => setPage(lastPage)}>
            <ChevronsLeft className="h-3.5 w-3.5" aria-hidden />
            <span className="sr-only">Newest</span>
          </Button>
          <Button variant="ghost" title="Newer" disabled={p === lastPage} onClick={() => setPage(Math.min(lastPage, p + 1))}>
            <ChevronLeft className="h-3.5 w-3.5" aria-hidden />
            Newer
          </Button>
          <Button variant="ghost" title="Older" disabled={p === 0} onClick={() => setPage(Math.max(0, p - 1))}>
            Older
            <ChevronRight className="h-3.5 w-3.5" aria-hidden />
          </Button>
          <Button variant="ghost" title="Oldest" disabled={p === 0} onClick={() => setPage(0)}>
            <ChevronsRight className="h-3.5 w-3.5" aria-hidden />
            <span className="sr-only">Oldest</span>
          </Button>
        </span>
      </div>
      {q.isLoading ? (
        <div className="space-y-2 p-4">
          <Skeleton className="h-8 w-full" />
          <Skeleton className="h-8 w-full" />
        </div>
      ) : (
        <table className="w-full table-fixed text-[12.5px]">
          <caption className="sr-only">Ledger leaves</caption>
          <thead>
            <tr className="text-left text-[12px] text-subtle">
              <th className="w-[4.5rem] px-4 py-2 font-normal">#</th>
              <th className="px-2 py-2 font-normal">Key</th>
              <th className="hidden px-2 py-2 font-normal md:table-cell">Output</th>
              <th className="w-[5.5rem] px-2 py-2 font-normal">Kind</th>
              <th className="hidden w-[9rem] px-2 py-2 font-normal sm:table-cell">Added by</th>
              <th className="hidden w-[6rem] px-4 py-2 text-right font-normal lg:table-cell">When</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-row border-t border-border">
            {rows.map((l) => (
              <tr key={l.i} className="hover:bg-hover">
                <td className="tabular px-4 py-1.5 text-muted">{count(l.i)}</td>
                <td className="truncate px-2 py-1.5">
                  <Link to={`/mbs/ledger?key=${l.key.slice(0, 16)}`} className="mono text-fg underline-offset-2 hover:underline">
                    {hex12(l.key)}
                  </Link>
                </td>
                <td className="mono hidden truncate px-2 py-1.5 text-muted md:table-cell">{hex12(l.out)}</td>
                <td className="truncate px-2 py-1.5 text-fg-2">{l.kind}</td>
                <td className="hidden truncate px-2 py-1.5 sm:table-cell">
                  <Link to={`/mbs/submissions/${encodeURIComponent(l.submission)}`} className="inline-flex min-w-0 items-center gap-1.5 text-fg-2 hover:text-fg">
                    <RepoGlyph repo={l.repo} size="sm" />
                    <span className="truncate">{repoShortName(l.repo)}</span>
                  </Link>
                </td>
                <td className="hidden px-4 py-1.5 text-right text-muted lg:table-cell">
                  <Time iso={l.at} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  )
}

function NodeCard({ n, head }: { n: MbsLedgerNode; head?: MbsLogHead }) {
  const [res, setRes] = useState<InclusionResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const verify = async () => {
    if (!head) return
    setBusy(true)
    setErr(null)
    setRes(null)
    try {
      const proof = await fetchProof([n.key], head.size)
      setRes(await verifyLogProof(proof, { size: head.size, root: head.root, keys: [n.key] }))
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'proof unavailable')
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="rise-in min-w-0 px-4 py-4">
      <div className="mb-3 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <span className="mono min-w-0 truncate text-[14px] font-semibold text-fg">{n.name}</span>
        <ToneBadge tone="ok" label={`leaf #${count(n.idx)}`} />
      </div>
      <Meta>
        <MetaRow label="Key">
          <span className="flex min-w-0 items-start gap-1">
            <code className="mono min-w-0 text-[12px] break-all">{n.key}</code>
            <CopyButton text={n.key} iconOnly variant="ghost" title="Copy key" />
          </span>
        </MetaRow>
        <MetaRow label="Output">
          <code className="mono text-[12px] break-all">{n.out}</code>
        </MetaRow>
        <MetaRow label="Kind">{n.kind}</MetaRow>
        <MetaRow label="Repository">{n.repo}</MetaRow>
        <MetaRow label="Appended">{n.appended_at ? <Time iso={n.appended_at} /> : '—'}</MetaRow>
        {!!n.submissions.length && (
          <MetaRow label="Used by">
            <ul className="space-y-1">
              {n.submissions.map((s) => (
                <li key={s.id}>
                  <Link to={`/mbs/submissions/${encodeURIComponent(s.id)}`} className="inline-flex items-center gap-1.5 text-fg underline-offset-2 hover:underline">
                    {repoShortName(s.repo)} {refLabel(s)}
                  </Link>
                  <span className="ml-2 text-[12px] text-muted">{s.st === 'hit' ? 'ledger hit' : s.st === 'ok' ? 'added it' : s.st}</span>
                </li>
              ))}
            </ul>
          </MetaRow>
        )}
      </Meta>
      {n.body && (
        <details className="mt-4 min-w-0">
          <summary className="cursor-pointer text-[12px] font-medium text-fg-2 hover:text-fg">Node body (command and inputs)</summary>
          <pre className="mbs-code mt-2 max-h-72 overflow-y-auto">{JSON.stringify(n.body, null, 2)}</pre>
        </details>
      )}
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <Button onClick={() => void verify()} disabled={busy || !head}>
          {busy ? <LoaderCircle className="spin h-3.5 w-3.5" aria-hidden /> : <ShieldCheck className="h-3.5 w-3.5" aria-hidden />}
          Verify inclusion at the current head
        </Button>
        <span aria-live="polite" className="text-[12.5px]">
          {res && (
            <span className={cn('inline-flex items-center gap-1.5', res.ok ? 'text-ok-ink' : 'text-fail-ink')}>
              {res.ok ? <CircleCheck className="h-4 w-4" aria-hidden /> : <CircleX className="h-4 w-4" aria-hidden />}
              {res.ok ? `Proven: root ${hex12(res.root)} at size ${count(res.size)}, checked in your browser` : `Proof failed: ${res.reason}`}
            </span>
          )}
          {err && <span className="text-fail-ink">Could not verify: {err}</span>}
        </span>
      </div>
    </div>
  )
}

function LookupForm({ initial, onSubmit }: { initial: string; onSubmit: (k: string) => void }) {
  const [text, setText] = useState(initial)
  const valid = KEY_RE.test(text.trim().toLowerCase())
  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (valid) onSubmit(text.trim().toLowerCase())
  }
  return (
    <form onSubmit={submit} className="flex min-w-0 flex-wrap items-end gap-2 px-4 pt-4">
      <label className="flex min-w-0 flex-[1_1_18rem] flex-col gap-1 text-[12px] text-muted">
        Node key (at least 8 hex characters)
        <input
          className="mbs-input mono"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="e.g. 1a2b3c4d5e6f"
          spellCheck={false}
          aria-invalid={!!text && !valid}
        />
      </label>
      <button
        type="submit"
        disabled={!valid}
        className="inline-flex h-[30px] items-center gap-1.5 rounded-md border border-border bg-surface px-3 text-[12px] font-medium text-fg-2 shadow-card transition-colors hover:border-border-strong hover:text-fg disabled:pointer-events-none disabled:opacity-50"
      >
        <Search className="h-3.5 w-3.5" aria-hidden />
        Look up
      </button>
    </form>
  )
}

const KEY_RE = /^[0-9a-f]{8,64}$/

function Lookup({ head }: { head?: MbsLogHead }) {
  const [sp, setSp] = useSearchParams()
  const key = (sp.get('key') ?? '').toLowerCase()
  const q = useMbsNode(KEY_RE.test(key) ? key : null)
  const go = (k: string) => {
    const next = new URLSearchParams(sp)
    next.set('key', k)
    setSp(next, { replace: true })
  }
  return (
    <Panel title="Look up a node">
      <LookupForm key={key} initial={key} onSubmit={go} />
      {!key ? (
        <p className="px-4 py-4 text-[13px] text-muted">Paste a key from a submission’s frontier map or the leaves below.</p>
      ) : q.isLoading ? (
        <div className="p-4">
          <Skeleton className="h-28 w-full" />
        </div>
      ) : q.isError ? (
        <p className="px-4 py-4 text-[13px] text-muted">
          {isNotFound(q.error) ? (
            <>
              <code className="mono text-fg">{key}</code> is not in the ledger. Nodes join it only when a verification is accepted.
            </>
          ) : (
            'The lookup failed.'
          )}
        </p>
      ) : q.data ? (
        <NodeCard n={q.data} head={head} />
      ) : null}
    </Panel>
  )
}

/** `/mbs/ledger` — the signed tree heads, every leaf, and a node lookup with inclusion proof. */
export function MbsLedgerPage() {
  const log = useMbsLog()
  const heads = useMbsLogHeads(50)
  const now = useNow(15_000)
  return (
    <MbsPage>
      {log.isError ? (
        <LoadError error={log.error} what="ledger" onRetry={() => void log.refetch()} />
      ) : (
        <div className="space-y-5">
          <Panel>
            <div className="flex min-w-0 flex-wrap items-start gap-x-10 gap-y-4 px-4 py-4">
              <div className="min-w-0">
                <div className="text-[12px] text-muted">Ledger size</div>
                <div className="tabular mt-1 text-[26px] leading-8 font-semibold tracking-[-0.02em] text-fg">{log.data ? count(log.data.size) : '—'}</div>
                <div className="text-[12px] text-subtle">verified nodes, append-only</div>
              </div>
              <div className="min-w-0 flex-1 basis-[18rem]">
                <div className="text-[12px] text-muted">Root of the latest signed tree head</div>
                <div className="mt-1.5 flex min-w-0 items-start gap-1">
                  <code className="mono min-w-0 text-[12.5px] break-all text-fg">{log.data?.root ?? '—'}</code>
                  {log.data && <CopyButton text={log.data.root} iconOnly variant="ghost" title="Copy root" />}
                </div>
                <div className="mt-1 text-[12px] text-subtle">
                  {log.data?.timestamp ? <>signed {formatAbsolute(log.data.timestamp)}</> : 'not signed yet'} · RFC 6962 Merkle log, SHA-256
                </div>
              </div>
            </div>
          </Panel>

          <Lookup head={log.data} />

          <div className="grid min-w-0 gap-5 xl:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
            <Panel title="Signed tree heads" aside={<span>newest first</span>} className="self-start">
              {heads.isLoading ? (
                <div className="p-4">
                  <Skeleton className="h-24 w-full" />
                </div>
              ) : heads.data?.length ? (
                <Heads heads={heads.data} now={now} />
              ) : (
                <Empty>No tree heads yet.</Empty>
              )}
            </Panel>
            <Panel title="Leaves">{log.data ? <Leaves size={log.data.size} /> : <Skeleton className="m-4 h-32" />}</Panel>
          </div>
        </div>
      )}
    </MbsPage>
  )
}
