/**
 * RFC 6962 Merkle hashing for MBS (Merkle Build Service), in the browser.
 *
 * Mirrors the server (`mbs.common`, from the Build Ledger PoC `lib/common.py`):
 *   kv_leaf(key, out) = sha256(bytes(key) || bytes(out))           (hex)
 *   leaf hash         = sha256(0x00 || leaf data)
 *   node hash         = sha256(0x01 || left || right)
 *   MTH splits at the largest power of two < n; MTH([]) = sha256("").
 * A multiproof is the list of every maximal subtree with no wanted leaf, in DFS order.
 * Hashing uses WebCrypto SHA-256, so a proof is checked on the reader's machine.
 */

export type Bytes = Uint8Array

const HEX_RE = /^[0-9a-f]*$/

export function fromHex(hex: string): Bytes {
  const h = hex.toLowerCase()
  if (h.length % 2 || !HEX_RE.test(h)) throw new Error(`not hex: ${hex.slice(0, 16)}`)
  const out = new Uint8Array(h.length / 2)
  for (let i = 0; i < out.length; i++) out[i] = parseInt(h.slice(i * 2, i * 2 + 2), 16)
  return out
}

export function toHex(b: Bytes): string {
  let s = ''
  for (const x of b) s += x.toString(16).padStart(2, '0')
  return s
}

function concat(...parts: Bytes[]): Bytes {
  const n = parts.reduce((a, p) => a + p.length, 0)
  const out = new Uint8Array(n)
  let o = 0
  for (const p of parts) {
    out.set(p, o)
    o += p.length
  }
  return out
}

function subtle(): SubtleCrypto {
  const s = globalThis.crypto?.subtle
  if (!s) throw new Error('WebCrypto is unavailable (needs a secure context: https or localhost)')
  return s
}

export async function sha256(data: Bytes): Promise<Bytes> {
  // Copy into a fresh ArrayBuffer so typed-array views over shared buffers hash correctly.
  const buf = new Uint8Array(data).buffer
  return new Uint8Array(await subtle().digest('SHA-256', buf))
}

export async function leafHash(dataHex: string): Promise<Bytes> {
  return sha256(concat(new Uint8Array([0]), fromHex(dataHex)))
}

export async function nodeHash(l: Bytes, r: Bytes): Promise<Bytes> {
  return sha256(concat(new Uint8Array([1]), l, r))
}

/** Ledger / DAG leaf data for a node: sha256(key || output), hex. */
export async function kvLeaf(keyHex: string, outHex: string): Promise<string> {
  return toHex(await sha256(concat(fromHex(keyHex), fromHex(outHex))))
}

/** Largest power of two strictly below n (n ≥ 2). */
export function split(n: number): number {
  let k = 1
  while (k * 2 < n) k *= 2
  return k
}

/** Merkle tree hash over leaf hashes. */
export async function mth(leaves: Bytes[]): Promise<Bytes> {
  const n = leaves.length
  if (n === 0) return sha256(new Uint8Array(0))
  if (n === 1) return leaves[0]
  const k = split(n)
  return nodeHash(await mth(leaves.slice(0, k)), await mth(leaves.slice(k)))
}

/** Subtree hashes proving `wanted` leaf indices (any order) against MTH(leaves). */
export async function multiproof(leaves: Bytes[], wanted: number[]): Promise<string[]> {
  const proof: string[] = []
  const ws0 = [...new Set(wanted)].sort((a, b) => a - b)
  const rec = async (lo: number, hi: number, ws: number[]): Promise<void> => {
    if (!ws.length) {
      proof.push(toHex(await mth(leaves.slice(lo, hi))))
      return
    }
    if (hi - lo === 1) return
    const mid = lo + split(hi - lo)
    await rec(lo, mid, ws.filter((w) => w < mid))
    await rec(mid, hi, ws.filter((w) => w >= mid))
  }
  if (leaves.length) await rec(0, leaves.length, ws0)
  return proof
}

/**
 * True iff `known` (index → leaf hash) plus `proof` rebuild `rootHex` for a tree of `size` leaves.
 * Rejects out-of-range indices, short proofs and leftover proof entries.
 */
export async function verifyMultiproof(
  rootHex: string,
  size: number,
  known: Map<number, Bytes>,
  proof: string[],
): Promise<boolean> {
  const idxs = [...known.keys()].sort((a, b) => a - b)
  if (!idxs.length || idxs.some((i) => !Number.isInteger(i) || i < 0 || i >= size)) return false
  let p = 0
  const rec = async (lo: number, hi: number, ws: number[]): Promise<Bytes> => {
    if (!ws.length) {
      if (p >= proof.length) throw new Error('short proof')
      return fromHex(proof[p++])
    }
    if (hi - lo === 1) return known.get(lo)!
    const mid = lo + split(hi - lo)
    const l = await rec(lo, mid, ws.filter((w) => w < mid))
    const r = await rec(mid, hi, ws.filter((w) => w >= mid))
    return nodeHash(l, r)
  }
  try {
    const got = await rec(0, size, idxs)
    return p === proof.length && toHex(got) === rootHex.toLowerCase()
  } catch {
    return false
  }
}

/** The `/log/proof` response (CONTRACT §7). */
export interface LogProof {
  size: number
  root: string
  indices: number[]
  leaves: [string, string][]
  proof: string[]
}

export interface InclusionResult {
  ok: boolean
  /** Leaves proven (when ok). */
  count: number
  size: number
  root: string
  reason?: string
}

/**
 * Check a `/log/proof` answer end to end: every (key, out) pair is re-hashed into its leaf,
 * the multiproof must rebuild the root, and the root/size must match the tree head we trust.
 */
export async function verifyLogProof(
  p: LogProof,
  expect?: { size?: number | null; root?: string | null; keys?: string[] },
): Promise<InclusionResult> {
  const base = { count: p.leaves?.length ?? 0, size: p.size, root: p.root }
  if (expect?.size != null && expect.size !== p.size)
    return { ...base, ok: false, reason: `proof is for a log of ${p.size} leaves, expected ${expect.size}` }
  if (expect?.root && expect.root.toLowerCase() !== p.root.toLowerCase())
    return { ...base, ok: false, reason: 'proof root differs from the signed tree head' }
  if (!p.indices?.length || p.indices.length !== p.leaves?.length)
    return { ...base, ok: false, reason: 'proof lists no leaves' }
  if (expect?.keys?.length) {
    const got = p.leaves.map(([k]) => k.toLowerCase())
    const missing = expect.keys.filter((k) => !got.some((g) => g.startsWith(k.toLowerCase())))
    if (missing.length) return { ...base, ok: false, reason: `proof omits ${missing.length} requested node(s)` }
  }
  try {
    const known = new Map<number, Bytes>()
    for (let i = 0; i < p.indices.length; i++) {
      const [k, o] = p.leaves[i]
      known.set(p.indices[i], await leafHash(await kvLeaf(k, o)))
    }
    const ok = await verifyMultiproof(p.root, p.size, known, p.proof)
    return ok ? { ...base, ok } : { ...base, ok, reason: 'the proof does not rebuild the root' }
  } catch (e) {
    return { ...base, ok: false, reason: e instanceof Error ? e.message : 'malformed proof' }
  }
}
