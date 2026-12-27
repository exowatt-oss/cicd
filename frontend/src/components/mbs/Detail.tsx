import { useState } from 'react'
import { ChevronRight, CircleCheck, CircleX, FlaskConical, LoaderCircle, PackageCheck, ShieldCheck } from 'lucide-react'

import {
  fetchLeaves,
  fetchProof,
  mbsFetch,
  type MbsLedgerNode,
  type MbsLogHead,
  type MbsNode,
  type MbsSubmission,
  type MbsTestRun,
} from '@/api/mbs'
import { Button, ExtLink, Meta, MetaRow, Tag } from '@/components/ui'
import { cn } from '@/lib/format'
import { bytes, codeHelp, count, groupNodes, hex12, nodeClass } from '@/lib/mbs'
import { verifyLogProof, type InclusionResult } from '@/lib/mbsMerkle'
import type { Tone } from '@/lib/status'

import { CmdChip, CopyButton, HexChip, ToneBadge } from './common'

// ----------------------------------------------------------------- reject

export function RejectPanel({ v }: { v: MbsSubmission }) {
  const r = v.reject
  if (!r) return null
  const title = r.title ?? codeHelp(r.code) ?? r.code
  const explained = !!r.title
  const verb = v.state === 'error' ? 'Errored' : 'Rejected'
  return (
    <section className="min-w-0 rounded-[10px] border border-fail/30 bg-fail-soft px-4 py-3.5" aria-label={`Why it was ${verb.toLowerCase()}`}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1.5">
        <ToneBadge tone="fail" label={`${verb} at ${r.tier}`} className="bg-surface" />
        <code className="mono rounded-[5px] bg-surface px-1.5 py-px text-[12px] font-medium text-fail-ink">{r.code}</code>
      </div>
      <p className="mt-2 text-[14px] font-semibold text-fg">{title}</p>
      {(r.node || r.files?.length) && (
        <dl className="mt-1.5 grid min-w-0 grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-0.5 text-[12.5px]">
          {r.node && (
            <>
              <dt className="text-muted">Node</dt>
              <dd className="mono min-w-0 truncate text-fg" title={r.node}>
                {r.node}
              </dd>
            </>
          )}
          {!!r.files?.length && (
            <>
              <dt className="text-muted">Differed</dt>
              <dd className="min-w-0">
                {r.files.map((f) => (
                  <code key={f} className="mono block truncate text-fg" title={f}>
                    {f.split('/').pop()}
                  </code>
                ))}
              </dd>
            </>
          )}
        </dl>
      )}
      {r.fix && <p className="mt-2 max-w-[80ch] text-[12.5px] text-fg-2">{r.fix}</p>}
      {r.cmd && <CmdChip cmd={r.cmd} label="Copy fix command" className="mt-2" />}
      {explained ? (
        r.message && (
          <details className="mt-2.5 min-w-0">
            <summary className="cursor-pointer text-[12px] text-muted select-none hover:text-fg">Verifier message</summary>
            <pre className="mbs-code mt-1.5 max-h-60 overflow-y-auto">{r.message}</pre>
          </details>
        )
      ) : (
        <p className="mono mt-1.5 text-[12.5px] leading-5 break-words text-fg-2">{r.message}</p>
      )}
    </section>
  )
}

// ----------------------------------------------------------------- release

export function ReleasePanel({ v }: { v: MbsSubmission }) {
  const r = v.release
  if (!r) return <p className="px-4 py-4 text-[13px] text-muted">This verification produced no release artifact.</p>
  const [owner, name] = v.repo.split('/')
  const manifest = `/api/mbs/v1/artifacts/${owner}/${name}/tree/${v.tree}/release`
  return (
    <div className="min-w-0 px-4 py-4">
      <div className="mb-3 flex min-w-0 items-center gap-2">
        <PackageCheck className={cn('h-4 w-4 shrink-0', r.deployable ? 'text-shipped' : 'text-subtle')} aria-hidden />
        <span className="text-[13px] font-medium text-fg">{r.deployable ? 'Deploys pull this binary' : 'Stored, not deployed'}</span>
        {!r.deployable && <Tag>artifact deploy off</Tag>}
      </div>
      <Meta>
        <MetaRow label="sha256">
          <span className="flex min-w-0 items-start gap-1">
            <code className="mono min-w-0 text-[12px] break-all">{r.sha256}</code>
            <CopyButton text={r.sha256} iconOnly variant="ghost" title="Copy sha256" />
          </span>
        </MetaRow>
        <MetaRow label="Size">
          <span className="tabular">{bytes(r.size)}</span>
        </MetaRow>
        <MetaRow label="Path">
          <code className="mono text-[12px] break-all">{r.path}</code>
        </MetaRow>
        <MetaRow label="Deploy">
          {r.deployable ? (
            <ExtLink href={manifest} className="text-[12.5px]">
              Release manifest for tree {v.tree.slice(0, 7)}
            </ExtLink>
          ) : (
            <span className="text-muted">Turn on artifact deploy for {name} to serve it.</span>
          )}
        </MetaRow>
      </Meta>
    </div>
  )
}

// ----------------------------------------------------------------- tests

const LIST_PROOF: Record<string, string> = { ledger: 'ledger hit', t2: 're-listed on T2' }
const RUN_PROOF: Record<string, string> = { ledger: 'ledger hit', t2: 're-run on T2' }

/**
 * The template's test runs. WHICH tests must pass is fixed by cicd (the base template's selection over the verified
 * test executable's list); THAT they pass is proven like every node: a ledger hit, or T2 re-running the test node on
 * cicd's machines until its output reproduces.
 */
export function TestsPanel({ v }: { v: MbsSubmission }) {
  const t = v.tests
  if (!t) return null
  const done = v.state === 'accepted'
  const failed = v.state === 'rejected' || v.state === 'error'
  const runs = `${count(t.runs.length)} run${t.runs.length === 1 ? '' : 's'}`
  return (
    <div className="min-w-0 px-4 py-4">
      <div className={cn('flex items-start gap-2 text-[13px]', done ? 'text-ok-ink' : failed ? 'text-fail-ink' : 'text-fg-2')}>
        {done ? (
          <CircleCheck className="mt-px h-4 w-4 shrink-0" aria-hidden />
        ) : failed ? (
          <CircleX className="mt-px h-4 w-4 shrink-0" aria-hidden />
        ) : (
          <FlaskConical className="mt-px h-4 w-4 shrink-0" aria-hidden />
        )}
        <span className="font-medium">
          {done
            ? `${count(t.passed)} of ${count(t.expected)} required test${t.expected === 1 ? '' : 's'} passed in ${runs}`
            : `${count(t.expected)} required test${t.expected === 1 ? '' : 's'} in ${runs}${failed ? ', not verified' : ', being verified'}`}
        </span>
      </div>
      <p className="mt-1.5 text-[12.5px] text-muted">
        Which tests: fixed by the base branch&rsquo;s template and the verified test list. That they pass: cicd re-runs each
        test run on its own machines (T2) unless the very same run is already in the ledger.
      </p>
      <div className="mt-3 divide-y divide-row border-t border-border">
        {t.runs.map((r) => (
          <TestRunRow key={r.name} r={r} done={done} />
        ))}
      </div>
      <Meta className="mt-3">
        <MetaRow label="Tests root">
          <HexChip value={t.root} label="tests root" />
        </MetaRow>
      </Meta>
    </div>
  )
}

function TestRunRow({ r, done }: { r: MbsTestRun; done: boolean }) {
  const meta = [
    `${r.package} · ${r.target}`,
    r.repeat > 1 ? `×${r.repeat}${r.concurrency > 1 ? `, ${r.concurrency} at once` : ''}` : null,
    r.services.length ? r.services.join(', ') : null,
    r.ignored ? `${count(r.ignored)} ignored` : null,
    r.test_proof ? (RUN_PROOF[r.test_proof] ?? r.test_proof) : null,
    r.testlist_proof ? `list ${LIST_PROOF[r.testlist_proof] ?? r.testlist_proof}` : null,
  ].filter(Boolean)
  return (
    <details className="group min-w-0 py-2">
      <summary className="flex min-w-0 cursor-pointer list-none flex-wrap items-center gap-x-3 gap-y-1 text-[12.5px] [&::-webkit-details-marker]:hidden">
        <ChevronRight className="-mr-1.5 h-3.5 w-3.5 shrink-0 text-subtle transition-transform group-open:rotate-90" aria-hidden />
        <FlaskConical className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden />
        <span className="mono text-fg">test:{r.name}</span>
        {done ? (
          <ToneBadge tone={r.passed === r.expected ? 'ok' : 'fail'} label={`${count(r.passed)}/${count(r.expected)} passed`} subtle />
        ) : (
          <span className="text-muted">{count(r.expected)} tests</span>
        )}
        <span className="min-w-0 truncate text-muted">{meta.join(' · ')}</span>
      </summary>
      <div className="mt-2 pl-[2.25rem]">
        <Meta>
          <MetaRow label="Run spec">
            <HexChip value={r.spec} label="run spec hash" />
          </MetaRow>
          <MetaRow label="Test list node">
            <HexChip value={r.testlist} label="testlist node key" />
          </MetaRow>
        </Meta>
        {r.names.length > 0 && (
          <ul className="mono mt-2 flex flex-wrap gap-x-3 gap-y-0.5 text-[12px] break-all text-fg-2" aria-label={`Tests in ${r.name}`}>
            {r.names.map((nm) => (
              <li key={nm}>{nm}</li>
            ))}
            {r.names_truncated && <li className="text-muted">…</li>}
          </ul>
        )}
      </div>
    </details>
  )
}

// ----------------------------------------------------------------- frontier table

/** Every node that was not a ledger hit, as text — the map's accessible twin. */
export function FrontierTable({ nodes }: { nodes: MbsNode[] }) {
  const [all, setAll] = useState(false)
  const rows = groupNodes(nodes.filter((n) => n.st !== 'hit'))
    .flatMap((g) => g.nodes)
    .sort((a, b) => order(a) - order(b) || (b.secs ?? 0) - (a.secs ?? 0))
  if (!rows.length) return <p className="text-[13px] text-muted">Every node was a ledger hit; nothing was re-run.</p>
  const shown = all ? rows : rows.slice(0, 12)
  return (
    <div className="min-w-0">
      <table className="w-full table-fixed text-[12.5px]">
        <caption className="sr-only">Nodes that were not ledger hits</caption>
        <thead>
          <tr className="text-left text-[12px] text-subtle">
            <th className="w-[6.75rem] py-1.5 font-normal sm:w-[9.5rem]">State</th>
            <th className="py-1.5 font-normal">Node</th>
            <th className="hidden w-[7.5rem] py-1.5 font-normal sm:table-cell">Key</th>
            <th className="w-[4.5rem] py-1.5 text-right font-normal">Time</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-row border-t border-border">
          {shown.map((n, i) => {
            const [tone, label] = STATE[nodeStateKey(n)]
            return (
              <tr key={`${n.k}-${i}`}>
                <td className="py-1.5">
                  <ToneBadge tone={tone} label={label} subtle />
                </td>
                <td className="mono truncate py-1.5 text-fg" title={n.name}>
                  {n.name}
                </td>
                <td className="mono hidden truncate py-1.5 text-muted sm:table-cell">{n.k}</td>
                <td className="tabular py-1.5 text-right text-fg-2">{n.secs != null ? `${n.secs < 1 ? n.secs.toFixed(2) : n.secs.toFixed(1)} s` : '—'}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      {rows.length > 12 && (
        <div className="mt-2">
          <Button variant="ghost" onClick={() => setAll(!all)} className="-ml-2">
            {all ? 'Show fewer' : `Show all ${count(rows.length)}`}
          </Button>
        </div>
      )}
    </div>
  )
}

const STATE: Record<string, [Tone, string]> = {
  new: ['ok', 'Matched'],
  pending: ['run', 'Waiting on T2'],
  mismatch: ['fail', 'Mismatch'],
  error: ['warn', 'Error'],
}
const nodeStateKey = (n: MbsNode) => (n.st === 'frontier' ? 'pending' : nodeClass(n.st))
const order = (n: MbsNode) => ({ mismatch: 0, error: 1, pending: 2, new: 3 })[nodeStateKey(n) as 'new'] ?? 4

// ----------------------------------------------------------------- inclusion proof

type Phase = 'idle' | 'running' | 'done'

/**
 * "Verify inclusion": ask the ledger for an RFC 6962 multiproof of this submission's nodes at
 * the tree head it was accepted under, then re-hash the leaves and rebuild the root here, in the
 * browser (WebCrypto SHA-256). The server is not trusted for the answer — only for the hashes.
 */
export function InclusionCheck({ v, nodes }: { v: MbsSubmission; nodes: MbsNode[] }) {
  const [phase, setPhase] = useState<Phase>('idle')
  const [res, setRes] = useState<(InclusionResult & { proofLen: number; partial: number | null }) | null>(null)
  const [err, setErr] = useState<string | null>(null)

  const run = async () => {
    setPhase('running')
    setErr(null)
    setRes(null)
    try {
      const sth: MbsLogHead = v.sth ?? (await mbsFetch<MbsLogHead>('/log'))
      let keys: string[] = []
      let partial: number | null = null
      if (v.sth && v.frontier > 0) {
        // the leaves this submission appended end at its tree head
        const want = Math.min(v.frontier, 64)
        const start = Math.max(0, v.sth.size - v.frontier - 4)
        const leaves = await fetchLeaves(start, Math.min(1000, v.frontier + 8))
        keys = leaves.filter((l) => l.submission === v.id).map((l) => l.key).slice(0, want)
        if (v.frontier > want) partial = v.frontier
      }
      if (!keys.length) {
        // nothing appended (all hits): prove a sample of the hits it reused. The node list only
        // carries 12-hex key prefixes, so resolve each to its full ledger key first.
        const hits = nodes.filter((n) => n.st === 'hit')
        const full = await Promise.all(
          hits.slice(0, 16).map((n) =>
            n.k.length === 64 ? n.k : mbsFetch<MbsLedgerNode>(`/nodes/${encodeURIComponent(n.k)}`).then((r) => r.key, () => null),
          ),
        )
        keys = full.filter((k): k is string => !!k)
        if (hits.length > keys.length) partial = hits.length
      }
      if (!keys.length) throw new Error('this submission has no ledger nodes to prove')
      const proof = await fetchProof(keys, sth.size)
      const r = await verifyLogProof(proof, { size: sth.size, root: sth.root, keys })
      setRes({ ...r, proofLen: proof.proof.length, partial })
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'the proof could not be fetched')
    } finally {
      setPhase('done')
    }
  }

  const sth = v.sth
  return (
    <div className="min-w-0 px-4 py-4">
      <Meta>
        <MetaRow label="Tree size">{sth ? <span className="tabular">{count(sth.size)} leaves</span> : <span className="text-muted">current head</span>}</MetaRow>
        <MetaRow label="Root">{sth ? <HexChip value={sth.root} label="tree head root" /> : '—'}</MetaRow>
      </Meta>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button onClick={() => void run()} disabled={phase === 'running'}>
          {phase === 'running' ? <LoaderCircle className="spin h-3.5 w-3.5" aria-hidden /> : <ShieldCheck className="h-3.5 w-3.5" aria-hidden />}
          {phase === 'running' ? 'Verifying…' : phase === 'done' ? 'Verify again' : 'Verify inclusion'}
        </Button>
        <span className="text-[12px] text-subtle">Checked in your browser with SHA-256.</span>
      </div>
      <div aria-live="polite" className="mt-3">
        {phase === 'done' && res && (
          <div className="rise-in min-w-0 text-[12.5px]">
            <div className={cn('flex items-start gap-2', res.ok ? 'text-ok-ink' : 'text-fail-ink')}>
              {res.ok ? <CircleCheck className="mt-px h-4 w-4 shrink-0" aria-hidden /> : <CircleX className="mt-px h-4 w-4 shrink-0" aria-hidden />}
              <span className="font-medium">
                {res.ok
                  ? `${count(res.count)} node${res.count === 1 ? '' : 's'} proven in the ledger`
                  : `Proof failed: ${res.reason}`}
              </span>
            </div>
            {res.ok && (
              <ul className="mt-1.5 space-y-0.5 pl-6 text-muted">
                <li>Re-hashed {count(res.count)} (key, output) leaves</li>
                <li>Combined them with {count(res.proofLen)} sibling hashes</li>
                <li>
                  Rebuilt root <code className="mono text-fg-2">{hex12(res.root)}</code> at size {count(res.size)} = the signed tree head
                </li>
                {res.partial && <li>Proved a sample: {count(res.count)} of {count(res.partial)} nodes</li>}
              </ul>
            )}
          </div>
        )}
        {phase === 'done' && err && (
          <div className="flex items-start gap-2 text-[12.5px] text-fail-ink">
            <CircleX className="mt-px h-4 w-4 shrink-0" aria-hidden />
            <span>Could not verify: {err}</span>
          </div>
        )}
      </div>
    </div>
  )
}
