import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react'
import { Play, RotateCcw } from 'lucide-react'

import { DEMO_SCENARIOS, errorCode, useDemoVerify, useTryToken, type MbsScenario, type MbsSubmission } from '@/api/mbs'
import { Segmented } from '@/components/ui'
import { cn } from '@/lib/format'
import { codeHelp, ms, replayPlan, SCENARIOS, STATIONS, type StationState } from '@/lib/mbs'
import { useReducedMotion } from '@/lib/mbsHooks'
import { TONES } from '@/lib/status'

import { ActionButton, Notice, ToneBadge } from './common'
import { Pipeline } from './Pipeline'

const HOP_MS = 520
const T2_MS = 1500
const LAST = STATIONS.length - 1

function stepMs(v: MbsSubmission, ...tiers: string[]): number | null {
  const hit = (v.steps ?? []).filter((s) => tiers.includes(s.tier.toUpperCase()))
  return hit.length ? hit.reduce((a, s) => a + (s.ms ?? 0), 0) : null
}

function notesFor(v: MbsSubmission): (ReactNode | undefined)[] {
  const accepted = v.state === 'accepted'
  const t0 = stepMs(v, 'T0A', 'T0B', 'T0')
  const t1 = stepMs(v, 'T1')
  const t2 = stepMs(v, 'T2')
  return [
    `${v.nodes} nodes in the demo sample`,
    `signed by ${v.signer}`,
    t0 != null ? `T0a + T0b in ${ms(t0)}` : undefined,
    t1 != null ? `${v.hits} hits in ${ms(t1)}` : undefined,
    t2 != null ? `${v.frontier} nodes, ${ms(t2)} (recorded timings)` : undefined,
    accepted ? 'mbs/verify ✓ (demo: not posted)' : undefined,
    accepted ? 'Release binary, by tree' : undefined,
    accepted ? 'Demo: nothing deploys' : undefined,
  ]
}

/**
 * Try it: replay a real verification of the demo sample (8 scenarios, honest or tampered) on the
 * pipeline rail, stopping at the tier that rejects, or check the shape of a pasted token.
 */
export function TryIt() {
  const [tab, setTab] = useState<'demo' | 'paste'>('demo')
  return (
    <div className="min-w-0">
      <Segmented
        label="Try it"
        value={tab}
        onChange={setTab}
        options={[
          { value: 'demo', label: 'Demo' },
          { value: 'paste', label: 'Paste a token' },
        ]}
      />
      <div className="mt-4">{tab === 'demo' ? <DemoRun /> : <PasteToken />}</div>
    </div>
  )
}

function DemoRun() {
  const id = useId()
  const [scenario, setScenario] = useState<MbsScenario>('forged_output')
  const run = useDemoVerify()
  const reduced = useReducedMotion()
  const [pos, setPos] = useState(-1)
  const [result, setResult] = useState<MbsSubmission | null>(null)
  const timers = useRef<number[]>([])

  const clear = () => {
    timers.current.forEach((t) => window.clearTimeout(t))
    timers.current = []
  }
  useEffect(() => clear, [])

  const start = () => {
    clear()
    setResult(null)
    setPos(0)
    run.mutate(scenario, {
      onSuccess: (v) => {
        const { stop } = replayPlan(v)
        if (reduced) {
          setPos(stop)
          setResult(v)
          return
        }
        let t = 0
        for (let i = 1; i <= stop; i++) {
          t += i === 5 ? T2_MS : HOP_MS
          const at = i
          timers.current.push(window.setTimeout(() => setPos(at), t))
        }
        timers.current.push(window.setTimeout(() => setResult(v), t + (stop === 4 ? T2_MS : HOP_MS)))
      },
      onError: () => setPos(-1),
    })
  }

  const plan = result ? replayPlan(result) : null
  const states: StationState[] = useMemo(() => {
    if (plan) return plan.final
    if (pos < 0) return STATIONS.map(() => 'idle')
    return STATIONS.map((_, i) => (i < pos ? 'ok' : i === pos ? 'active' : 'idle'))
  }, [plan, pos])
  const running = pos >= 0 && !result
  const progress = Math.max(0, (plan ? plan.stop : pos) / LAST)
  const sc = SCENARIOS[scenario]

  return (
    <div className="min-w-0">
      <div className="flex min-w-0 flex-wrap items-end gap-x-3 gap-y-2">
        <label htmlFor={`${id}-sc`} className="flex min-w-0 flex-col gap-1 text-[12px] text-muted">
          Scenario
          <select
            id={`${id}-sc`}
            className="mbs-select w-[16rem]"
            value={scenario}
            disabled={running}
            onChange={(e) => {
              setScenario(e.target.value as MbsScenario)
              clear()
              setPos(-1)
              setResult(null)
            }}
          >
            {DEMO_SCENARIOS.map((s) => (
              <option key={s} value={s}>
                {SCENARIOS[s].label}
              </option>
            ))}
          </select>
        </label>
        <ActionButton onClick={start} disabled={running || run.isPending}>
          {result ? <RotateCcw className="h-3.5 w-3.5" aria-hidden /> : <Play className="h-3.5 w-3.5" aria-hidden />}
          {result ? 'Run again' : running ? 'Verifying…' : 'Run demo'}
        </ActionButton>
      </div>
      <p className="mt-2 max-w-[72ch] text-[12.5px] text-fg-2">
        <span className="font-medium text-fg">The attack:</span> {sc.attack}
      </p>

      <div className="mt-5 rounded-[10px] border border-border bg-surface-2 px-3 py-4 sm:px-4">
        <Pipeline
          mode="replay"
          states={states}
          progress={progress}
          done={!!result}
          notes={result ? notesFor(result) : undefined}
          label="Demo verification, step by step"
        />
      </div>

      <div aria-live="polite" className="mt-4 min-h-6">
        {run.isError && <Notice tone="fail">The demo could not run: {errorCode(run.error) ?? (run.error as Error).message}</Notice>}
        {result && <Verdict v={result} />}
      </div>
    </div>
  )
}

function Verdict({ v }: { v: MbsSubmission }) {
  const ok = v.state === 'accepted'
  const hint = codeHelp(v.reject?.code)
  return (
    <div className="rise-in min-w-0">
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1.5">
        <ToneBadge tone={ok ? 'ok' : 'fail'} label={ok ? 'Accepted' : `Rejected at ${v.reject?.tier ?? '?'}`} />
        {v.reject && <code className="mono rounded-[5px] bg-fail-soft px-1.5 py-px text-[12px] text-fail-ink">{v.reject.code}</code>}
        <span className="text-[12.5px] text-fg-2">
          {ok ? 'Every tier passed; the release binary is the one the honest build produces.' : v.reject?.message}
        </span>
      </div>
      {hint && !ok && <p className="mt-1.5 text-[12.5px] text-muted">{hint}</p>}
      {!!v.steps?.length && (
        <ol className="mt-3 grid min-w-0 gap-1.5 sm:grid-cols-2 lg:grid-cols-4">
          {v.steps.map((s, i) => {
            const t = TONES[s.ok ? 'ok' : 'fail']
            return (
              <li key={i} className="mbs-step-in flex min-w-0 items-start gap-2 rounded-lg border border-border bg-surface px-2.5 py-2" style={{ animationDelay: `${i * 60}ms` }}>
                <t.icon className={cn('mt-px h-4 w-4 shrink-0', t.mark)} aria-hidden />
                <span className="min-w-0 text-[12px]">
                  <span className="flex items-baseline gap-2">
                    <span className="font-semibold text-fg">{s.tier}</span>
                    <span className={cn('font-medium', t.ink)}>{s.ok ? 'passed' : 'rejected'}</span>
                    <span className="tabular ml-auto text-fg-2">{ms(s.ms)}</span>
                  </span>
                  <span className="mt-0.5 block break-words text-muted">{s.detail}</span>
                </span>
              </li>
            )
          })}
        </ol>
      )}
    </div>
  )
}

const SAMPLE_HINT = '{"v":"mbs/1","platform":"linux/amd64","repo":"Exowatt-Labs/bingo", …}'

function PasteToken() {
  const id = useId()
  const [tok, setTok] = useState('')
  const [sig, setSig] = useState('')
  const check = useTryToken()
  return (
    <div className="min-w-0">
      <p className="text-[12.5px] text-muted">
        From <code className="mono text-[12px]">.mbs/out/</code> — checked, never recorded.
      </p>
      <div className="mt-3 grid min-w-0 gap-3 lg:grid-cols-2">
        <label htmlFor={`${id}-tok`} className="flex min-w-0 flex-col gap-1 text-[12px] text-muted">
          token.json
          <textarea
            id={`${id}-tok`}
            className="mbs-input mono h-36 resize-y text-[12px]"
            spellCheck={false}
            placeholder={SAMPLE_HINT}
            value={tok}
            onChange={(e) => setTok(e.target.value)}
          />
        </label>
        <label htmlFor={`${id}-sig`} className="flex min-w-0 flex-col gap-1 text-[12px] text-muted">
          token.sig
          <textarea
            id={`${id}-sig`}
            className="mbs-input mono h-36 resize-y text-[12px]"
            spellCheck={false}
            placeholder="-----BEGIN SSH SIGNATURE-----"
            value={sig}
            onChange={(e) => setSig(e.target.value)}
          />
        </label>
      </div>
      <div className="mt-3">
        <ActionButton disabled={!tok.trim() || check.isPending} onClick={() => check.mutate({ token_json: tok, sig })}>
          {check.isPending ? 'Checking…' : 'Check token'}
        </ActionButton>
      </div>
      <div aria-live="polite" className="mt-3">
        {check.isError && <Notice tone="fail">The check could not run: {errorCode(check.error) ?? (check.error as Error).message}</Notice>}
        {check.data && (
          <div className="rise-in">
            <ToneBadge tone={check.data.ok ? 'ok' : 'fail'} label={check.data.ok ? 'Token looks valid' : 'Token has problems'} />
            <ul className="mt-2 divide-y divide-row rounded-lg border border-border bg-surface">
              {check.data.checks.map((c, i) => {
                const t = TONES[c.ok ? 'ok' : 'fail']
                return (
                  <li key={i} className="flex min-w-0 items-start gap-2 px-3 py-2 text-[12.5px]">
                    <t.icon className={cn('mt-px h-4 w-4 shrink-0', t.mark)} aria-hidden />
                    <span className="w-32 shrink-0 font-medium text-fg">{c.name}</span>
                    <span className="min-w-0 flex-1 break-words text-fg-2">
                      {c.message}
                      {c.code && !c.ok && <code className="mono ml-2 text-[11.5px] text-fail-ink">{c.code}</code>}
                    </span>
                    <span className="sr-only">{c.ok ? 'passed' : 'failed'}</span>
                  </li>
                )
              })}
            </ul>
          </div>
        )}
      </div>
    </div>
  )
}
