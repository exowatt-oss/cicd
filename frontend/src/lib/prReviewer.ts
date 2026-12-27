/** Display helpers for the PR Reviewer page (pure, unit-tested). */
import type {
  PrrDerived,
  PrrEngine,
  PrrFindings,
  PrrOrg,
  PrrPoller,
  PrrReview,
  PrrRoutingSummary,
  PrrTier,
} from '@/api/prReviewer'
import { formatDuration } from '@/lib/format'
import type { Tone } from '@/lib/status'

/** Gateway aliases the reviewer reports → the model's name. */
const MODELS: Record<string, string> = {
  terra: 'GPT-6.1 Terra',
  sol: 'GPT-6.1 Sol',
  luna: 'GPT-5.6 Luna',
}

/** "sol" → "Sol", "exowatt/luna" → "Luna": the short lane name for compact lines. */
export function modelShort(model: string): string {
  const full = modelLabel(model)
  const last = full.split(' ').pop() ?? full
  return last && last !== '—' ? last : model
}

/** Percent of input tokens served from cache; null when there was no input. */
export function cachePct(cached?: number | null, input?: number | null): number | null {
  if (!input || input <= 0 || cached == null || cached < 0) return null
  return Math.round((cached / input) * 1000) / 10
}

/** The note shown while Graft runs in fallback: calm, factual, never alarming. */
export const FALLBACK_NOTE = "Graft ONNX trunk isn't hydrated on this host, so chunks run on the safe Sol lanes."

/**
 * The muted lines under the engine name: "Graft v2 L14 router · Sol / Luna / Terra · 1.5s KV
 * stagger", plus a note when Graft is in fallback and every chunk takes the Sol lanes.
 */
export function engineDetail(e?: PrrEngine | null): { detail: string | null; note: string | null } {
  // A single-model engine has nothing to add under its own name.
  if (!e || !e.router) return { detail: null, note: null }
  const parts = [`${routerName(e)} router`]
  const models = (e.models ?? []).filter(Boolean)
  if (models.length) parts.push(models.map(modelShort).join(' / '))
  if (e.kv_stagger_s != null && e.kv_stagger_s > 0) parts.push(`${e.kv_stagger_s}s KV stagger`)
  if (e.graft_load_ms != null) parts.push(`${ms(e.graft_load_ms)} load`)
  const note = e.router_status === 'fallback_sol_lanes' ? FALLBACK_NOTE : null
  return { detail: parts.join(' · '), note }
}

/** "Graft v2 L14 CPU" → "Graft v2 L14". */
export function routerName(e?: PrrEngine | null): string {
  return (e?.router || 'Graft v2 L14').replace(/\s+CPU$/i, '')
}

export type RouterKind = 'active' | 'fallback' | 'off' | 'unknown' | 'none'

/**
 * The router's state in calm words: "Graft v2 L14 · active", "Graft fallback · Sol lanes".
 * `none` is a single-model engine (or no engine reported), which has no router at all.
 */
export function routerState(e?: PrrEngine | null): { kind: RouterKind; label: string } {
  if (!e || !e.router) return { kind: 'none', label: 'No router' }
  switch (e.router_status) {
    case 'active':
      return { kind: 'active', label: `${routerName(e)} · active` }
    case 'fallback_sol_lanes':
      return { kind: 'fallback', label: 'Graft fallback · Sol lanes' }
    case 'disabled':
      return { kind: 'off', label: 'Graft off · Sol lanes' }
    default:
      return { kind: 'unknown', label: routerName(e) }
  }
}

export interface LaneInfo {
  tier: PrrTier
  name: string
  /** The workers this lane runs. */
  models: string
  /** What Graft sends it. */
  risk: string
  /** Short name for compact chips. */
  short: string
}

/** The three Graft lanes, in risk order. */
export const LANES: LaneInfo[] = [
  { tier: 'T0', name: 'Fast Lane', short: 'Fast', models: 'Terra-medium', risk: 'Low-risk diffs' },
  { tier: 'T1', name: 'Balanced Lane', short: 'Balanced', models: 'Sol-medium', risk: 'Moderate diffs' },
  { tier: 'T2', name: 'Parallel Squad', short: 'Squad', models: '2–3× Sol-medium + Luna-medium', risk: 'High-risk diffs' },
]

export function laneOf(tier?: string | null): LaneInfo | null {
  return LANES.find((l) => l.tier === tier) ?? null
}

/** Each lane's reviews and share of the classified total (null shares when nothing was classified). */
export function laneSplit(r?: PrrRoutingSummary | null): { lane: LaneInfo; n: number; pct: number | null }[] {
  const counts = LANES.map((lane) => ({ lane, n: Math.max(0, r?.tiers?.[lane.tier] ?? 0) }))
  const total = counts.reduce((a, c) => a + c.n, 0)
  return counts.map((c) => ({ ...c, pct: total > 0 ? Math.round((c.n / total) * 100) : null }))
}

/** The hero's honest caption until route telemetry arrives. */
export const EMPTY_ROUTING_CAPTION = 'Per-PR routing breakdown populates as new Wingman v2 reviews complete'

/** True when the reviewer sent route telemetry with at least one classified review. */
export function hasRouting(r?: PrrRoutingSummary | null): r is PrrRoutingSummary {
  return !!r && r.classified_reviews > 0
}

/** A listed org with neither an app installation nor coverage: a placeholder (e.g. a rename). */
export function isPlaceholderOrg(o: PrrOrg): boolean {
  return o.installation_id == null && o.repos_covered == null
}

/** The orgs the reviewer really covers, and their repo total (null when none reports a count). */
export function coverage(orgs: PrrOrg[]): { orgs: PrrOrg[]; repos: number | null } {
  const real = orgs.filter((o) => !isPlaceholderOrg(o))
  const counted = real.filter((o) => o.repos_covered != null)
  return { orgs: real, repos: counted.length ? counted.reduce((a, o) => a + (o.repos_covered ?? 0), 0) : null }
}

/**
 * Is the poller failing right now? Only when it never polled, or its latest error is not older
 * than its latest poll. An error followed by a successful poll is `recovered`, not failing.
 */
export function pollerHealth(p?: PrrPoller | null): {
  failing: boolean
  recovered: boolean
  error: string | null
  at: string | null
} {
  if (!p) return { failing: false, recovered: false, error: null, at: null }
  const poll = p.last_poll_at ? Date.parse(p.last_poll_at) : NaN
  const err = p.last_error_at ? Date.parse(p.last_error_at) : NaN
  const failing = !Number.isFinite(poll) || (Number.isFinite(err) && err >= poll)
  const error = p.last_error?.trim() || null
  return { failing, recovered: !failing && !!error, error, at: p.last_error_at ?? null }
}

export type RouteView =
  | {
      kind: 'graft'
      lane: LaneInfo
      cpuMs: number | null
      p: number | null
      hunks: number | null
      workers: number | null
      models: string[]
    }
  | { kind: 'fallback'; lane: LaneInfo | null; reason: string; models: string[]; hunks: number | null }
  | { kind: 'engine'; label: string; title: string }
  | { kind: 'none' }

const FALLBACK_REASONS: Record<string, string> = {
  fallback_no_hunks: 'no scorable hunks',
  fallback_unavailable: 'router unavailable',
  fallback_error: 'router error',
}

/**
 * One review's journey through the engine. A routed review shows Graft's real numbers; a
 * fallback says "Sol lanes"; a review from before route telemetry only names its engine.
 */
export function routeView(r: Pick<PrrReview, 'route' | 'engine'>): RouteView {
  const rt = r.route
  if (rt) {
    const lane = laneOf(rt.tier)
    const models = (rt.models ?? []).filter(Boolean)
    const src = rt.source ?? 'graft_v2'
    if (src !== 'graft_v2' || !lane) {
      return {
        kind: 'fallback',
        lane,
        reason: FALLBACK_REASONS[src] ?? skipLabel(src).toLowerCase(),
        models,
        hunks: rt.hunks ?? null,
      }
    }
    return {
      kind: 'graft',
      lane,
      cpuMs: rt.cpu_ms ?? null,
      p: rt.p_chunk ?? null,
      hunks: rt.hunks ?? null,
      workers: rt.workers ?? null,
      models,
    }
  }
  if (r.engine === 'sol_prod') return { kind: 'engine', label: 'Sol-high (v1)', title: 'Reviewed by the single-model Sol-high reviewer' }
  if (r.engine === 'v2_a57')
    return { kind: 'engine', label: 'Wingman v2', title: 'Reviewed by Wingman v2 before per-PR route telemetry' }
  if (r.engine) return { kind: 'engine', label: r.engine, title: `Engine ${r.engine}` }
  return { kind: 'none' }
}

/** Milliseconds for router timings: "4.2 ms", "25 ms", "413 ms", "1.5 s"; "—" when unknown. */
export function ms(v?: number | null): string {
  if (v == null || !Number.isFinite(v) || v < 0) return '—'
  // a no-break space: "413 ms" never wraps between the number and its unit
  if (v < 10) return `${(Math.round(v * 10) / 10).toString()}\u00a0ms`
  if (v < 1000) return `${Math.round(v)}\u00a0ms`
  return `${(v / 1000).toFixed(1).replace(/\.0$/, '')}\u00a0s`
}

/** Per-review money, to the tenth of a cent under $1: "$0.024". */
export function usdFine(v?: number | null): string {
  if (v == null || Number.isNaN(v)) return '—'
  const a = Math.abs(v)
  if (a === 0 || a >= 1) return usd(v)
  const s = a < 0.001 ? '<$0.001' : `$${a.toFixed(3)}`
  return v < 0 ? `−${s}` : s
}

/** Review time: "11.4s" under a minute, "2m 3s" above. */
export function latency(s?: number | null): string {
  if (s == null || !Number.isFinite(s) || s < 0) return '—'
  return s < 60 ? `${s.toFixed(1)}s` : formatDuration(s)
}

/** Share of the monthly cap as words: "27%", "<1%" for a sliver, null without a cap. */
export function capPct(f?: number | null): string | null {
  if (f == null || !Number.isFinite(f) || f < 0) return null
  if (f > 0 && f < 0.01) return '<1%'
  return `${Math.round(f * 100)}%`
}

/** How much cheaper than the Copilot estimate, percent (negative = costs more); null without a baseline. */
export function savingPct(d?: PrrDerived | null): number | null {
  if (!d || d.saving_usd == null || !d.copilot_estimate_usd) return null
  return Math.round((d.saving_usd / d.copilot_estimate_usd) * 100)
}

/** "sol" / "openai/sol" → "GPT-6.1 Sol"; "gpt-6.1-sol" → "GPT-6.1 Sol"; with " · xhigh". */
export function modelLabel(model?: string | null, effort?: string | null): string {
  let name = '—'
  if (model) {
    const bare = model.trim().replace(/^.*\//, '')
    const key = bare.toLowerCase()
    if (MODELS[key]) name = MODELS[key]
    else if (/^gpt-[\d.]+/i.test(bare)) {
      const [, ver, rest] = bare.match(/^gpt-([\d.]+)-?(.*)$/i) ?? []
      const words = (rest ?? '').split(/[-_\s]+/).filter(Boolean).map((w) => w[0].toUpperCase() + w.slice(1))
      name = [`GPT-${ver}`, ...words].join(' ')
    } else name = bare
  }
  return effort ? `${name} · ${effort}` : name
}

/** $ with as many decimals as the size needs: $0.08, $4.20, $128, $1,284, $12.3k. */
export function usd(v?: number | null): string {
  if (v == null || Number.isNaN(v)) return '—'
  const neg = v < 0
  const a = Math.abs(v)
  let s: string
  if (a === 0) s = '$0'
  else if (a < 0.01) s = '<$0.01'
  else if (a < 100) s = `$${a.toFixed(2)}`
  else if (a < 10_000) s = `$${Math.round(a).toLocaleString('en-US')}`
  else s = `$${(a / 1000).toFixed(1).replace(/\.0$/, '')}k`
  return neg ? `−${s}` : s
}

/** 1284 → "1,284"; 14_637_104 → "14.6M"; 860_000 → "860k". */
export function compact(n?: number | null): string {
  if (n == null || Number.isNaN(n)) return '—'
  const a = Math.abs(n)
  if (a < 10_000) return Math.round(n).toLocaleString('en-US')
  if (a < 1_000_000) return `${Math.round(n / 1000)}k`
  return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`
}

const SKIPS: Record<string, string> = {
  draft: 'Draft',
  bot: 'Bot author',
  lockfile_only: 'Lockfiles only',
  merged_during_wait: 'Merged during wait',
  closed: 'Closed',
  opted_out: 'Opted out',
  daily_cap: 'Daily cap',
  too_large: 'Too large',
  unchanged_diff: 'Unchanged diff',
  max_rounds: 'Max rounds',
  closed_during_review: 'Closed during review',
  merged_during_review: 'Merged during review',
  superseded: 'Superseded',
  already_reviewed: 'Already reviewed',
}

export function skipLabel(reason?: string | null): string {
  if (!reason) return 'Skipped'
  if (SKIPS[reason]) return SKIPS[reason]
  const s = reason.replace(/[_-]+/g, ' ').trim()
  return s ? s[0].toUpperCase() + s.slice(1) : 'Skipped'
}

const KINDS: Record<string, string> = { full: 'Full', incremental: 'Incremental', on_demand: 'On demand' }

export function kindLabel(kind?: string | null): string {
  if (!kind) return '—'
  return KINDS[kind] ?? skipLabel(kind)
}

/** Budget guard → tone + words (the reviewer holds new full reviews at 90 % of the cap, all at 99 %). */
export function guardInfo(guard?: string | null): { tone: Tone; label: string } {
  switch (guard) {
    case 'ok':
    case undefined:
    case null:
    case '':
      return { tone: 'ok', label: 'Accepting reviews' }
    case 'paused_full':
      return { tone: 'warn', label: 'Full reviews paused' }
    case 'paused_all':
      return { tone: 'fail', label: 'All reviews paused' }
    default:
      return { tone: 'warn', label: skipLabel(guard) }
  }
}

/** Poller state → tone + words; a poll older than 5 minutes is stale whatever the state says. */
export function pollerInfo(
  state?: string | null,
  lastPollAt?: string | null,
  now: number = Date.now(),
): { tone: Tone; label: string; stale: boolean } {
  const s = (state ?? '').toLowerCase()
  const t = lastPollAt ? Date.parse(lastPollAt) : NaN
  const stale = Number.isFinite(t) && now - t > 5 * 60_000
  let out: { tone: Tone; label: string }
  if (['running', 'ok', 'polling', 'healthy', 'live'].includes(s)) out = { tone: 'ok', label: 'Polling' }
  else if (s === 'idle') out = { tone: 'ok', label: 'Idle' }
  else if (['draining', 'paused', 'starting'].includes(s)) out = { tone: 'warn', label: s[0].toUpperCase() + s.slice(1) }
  else if (['error', 'failed', 'crashed'].includes(s)) out = { tone: 'fail', label: 'Error' }
  else if (['stopped', 'down', 'dead'].includes(s)) out = { tone: 'fail', label: 'Stopped' }
  else out = { tone: 'idle', label: s ? s[0].toUpperCase() + s.slice(1) : 'Unknown' }
  if (stale && out.tone === 'ok') return { tone: 'warn', label: 'Not polling', stale }
  return { ...out, stale }
}

export interface FindingPart {
  key: keyof PrrFindings
  n: number
  label: string
  tone: 'fail' | 'warn' | 'muted'
}

/** Non-zero finding counts, most severe first: "1 critical", "2 major", "3 minor", "4 suggestions". */
export function findingParts(f?: PrrFindings | null): FindingPart[] {
  if (!f) return []
  const parts: FindingPart[] = [
    { key: 'critical', n: f.critical, label: 'critical', tone: 'fail' },
    { key: 'major', n: f.major, label: 'major', tone: 'warn' },
    { key: 'minor', n: f.minor, label: 'minor', tone: 'muted' },
    { key: 'suggestions', n: f.suggestions, label: f.suggestions === 1 ? 'suggestion' : 'suggestions', tone: 'muted' },
  ]
  return parts.filter((p) => p.n > 0)
}

/** "exowatt-oss/cicd" → "cicd". */
export function repoName(repo: string): string {
  return repo.includes('/') ? repo.slice(repo.indexOf('/') + 1) : repo
}

/** "3 reviews", "1 review". */
export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString('en-US')} ${n === 1 ? one : many}`
}

/** A git SHA version → its short form; anything else as sent. */
export function versionLabel(v?: string | null): string {
  if (!v) return '—'
  return /^[0-9a-f]{12,64}$/i.test(v) ? v.slice(0, 7) : v
}

/** "2026-10-07" (a UTC day) → "Oct 7". */
export function dayLabel(day: string): string {
  return new Date(`${day}T12:00:00Z`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

/** Calendar dates the reviewer keeps in UTC (budget reset, go-live cutoff). */
export function shortDate(iso?: string | null): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric', timeZone: 'UTC' })
}

/** The engine in two words for the headline: "Wingman v2", or the legacy model's name. */
export function engineShort(e?: PrrEngine | null, model?: string | null): string {
  if (e?.name === 'v2_a57') return 'Wingman v2'
  if (e?.label) return e.label
  return model ? modelLabel(model) : 'Reviewer'
}
