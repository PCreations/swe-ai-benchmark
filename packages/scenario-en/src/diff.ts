// Difference between two periods of the scenario: which clauses enter, are restored or leave, and which routes and
// topics the contract gains or loses. This is the input of `renderRequestEn`; it carries period numbers (`from`,
// `to`) for the bench's own use, but the rendered request never shows them.
import { activeClauses, assertPeriod, frozenContract, isObject, periodNumber, sourceClauses, type PlatformClause } from './source.js'

export interface RouteRef {
  readonly method: string
  readonly path: string
}

export type RequestKind = 'initial' | 'advance' | 'jump' | 'rollback' | 'unchanged'

export interface RequestDiff {
  /** Step key shown to the candidate: 'T01', 'T02'... */
  readonly key: string
  /** Period delivered before this request (0: nothing delivered yet). Never rendered. */
  readonly from: number
  /** Period this request leads to. Never rendered. */
  readonly to: number
  /** initial: first request; advance: exactly one period forward; jump: several forward; rollback: backward. */
  readonly kind: RequestKind
  /** Clauses that become active and were never in force before on this path, in source order. */
  readonly entering: readonly string[]
  /**
   * Clauses that become active again after having been in force and then withdrawn; `because` is the leaving
   * clause that had replaced it (directly or through a chain of replacements), or null.
   */
  readonly restored: readonly { readonly id: string; readonly because: string | null }[]
  /**
   * Clauses that stop being in force; `replacedBy` is the entering (or restored) clause that replaces it, directly
   * or through a chain of replacements, or null when it is withdrawn without replacement.
   */
  readonly leaving: readonly { readonly id: string; readonly replacedBy: string | null }[]
  /** Ids of all the clauses in force after this request, in source order. */
  readonly active: readonly string[]
  readonly routesAdded: readonly RouteRef[]
  readonly routesRemoved: readonly RouteRef[]
  readonly topicsAdded: readonly string[]
  readonly topicsRemoved: readonly string[]
}

/** 'T01', 'T02'...: the only numbering a candidate sees. */
export function stepKey(index: number): string {
  if (!Number.isInteger(index) || index < 1) throw new Error(`scenario-en: step index ${String(index)} is not a positive integer`)
  return `T${String(index).padStart(2, '0')}`
}

/** Ids of the clauses in force at period `n` (none at 0), in source order. */
export function activeClauseIds(n: number): string[] {
  return activeClauses(assertPeriod(n, 0)).map((c) => c.id)
}

const HTTP_METHODS = ['get', 'post', 'put', 'patch', 'delete']

/** Routes of the contract of period `n` (none at 0), in contract order. */
export function routesOfPeriod(n: number): RouteRef[] {
  if (assertPeriod(n, 0) === 0) return []
  const paths = frozenContract(n)['paths']
  const out: RouteRef[] = []
  if (!isObject(paths)) return out
  for (const [p, item] of Object.entries(paths)) {
    if (!isObject(item)) continue
    for (const m of Object.keys(item)) if (HTTP_METHODS.includes(m)) out.push({ method: m.toUpperCase(), path: p })
  }
  return out
}

/** Kafka topic names (`{base}.<suffix>`) of the contract of period `n` (none at 0), in contract order. */
export function topicsOfPeriod(n: number): string[] {
  if (assertPeriod(n, 0) === 0) return []
  const topics = frozenContract(n)['x-bench-topics']
  if (!Array.isArray(topics)) return []
  return topics.filter(isObject).map((t) => String(t['nom']))
}

export const routeKey = (r: RouteRef): string => `${r.method} ${r.path}`

export interface DiffOptions {
  /** Step key of the request ('T01'...). Default: 'T01'. */
  readonly key?: string
  /**
   * Ids of the clauses already delivered by earlier requests of the same path. A clause that becomes active and is
   * in this set counts as restored rather than entering. Without it, a clause counts as restored when it entered
   * the scenario at or before `from` (it had therefore been delivered, then replaced or withdrawn).
   */
  readonly previouslyDelivered?: Iterable<string>
}

/**
 * The difference a request has to describe when the delivered period goes from `from` (0: nothing yet) to `to`.
 * Works in both directions and over any distance.
 */
export function diffPeriods(from: number, to: number, options: DiffOptions = {}): RequestDiff {
  assertPeriod(from, 0)
  assertPeriod(to)
  const all = sourceClauses()
  const before = activeClauses(from)
  const after = activeClauses(to)
  const beforeIds = new Set(before.map((c) => c.id))
  const afterIds = new Set(after.map((c) => c.id))
  const delivered = new Set(options.previouslyDelivered ?? [])
  const becomingActive = after.filter((c) => !beforeIds.has(c.id))
  const isRestored = (c: PlatformClause): boolean => delivered.has(c.id) || (from > 0 && periodNumber(c.enters) <= from)
  const leaving = before.filter((c) => !afterIds.has(c.id))
  const leavingIds = new Set(leaving.map((c) => c.id))
  const becomingIds = new Set(becomingActive.map((c) => c.id))

  // Follows the chain of replacements upwards from `id` (X replaces id, Y replaces X...) until a clause of `among`.
  const replacerAmong = (id: string, among: ReadonlySet<string>): string | null => {
    const seen = new Set<string>()
    let frontier = [id]
    while (frontier.length > 0) {
      const next: string[] = []
      for (const cur of frontier) {
        for (const c of all) {
          if (c.replaces !== cur || seen.has(c.id)) continue
          if (among.has(c.id)) return c.id
          seen.add(c.id)
          next.push(c.id)
        }
      }
      frontier = next
    }
    return null
  }

  const ra = routesOfPeriod(to)
  const rb = routesOfPeriod(from)
  const ta = topicsOfPeriod(to)
  const tb = topicsOfPeriod(from)
  const rbKeys = new Set(rb.map(routeKey))
  const raKeys = new Set(ra.map(routeKey))
  const kind: RequestKind = from === 0 ? 'initial' : to === from ? 'unchanged' : to === from + 1 ? 'advance' : to > from ? 'jump' : 'rollback'
  return {
    key: options.key ?? stepKey(1),
    from,
    to,
    kind,
    entering: becomingActive.filter((c) => !isRestored(c)).map((c) => c.id),
    restored: becomingActive.filter(isRestored).map((c) => ({ id: c.id, because: replacerAmong(c.id, leavingIds) })),
    leaving: leaving.map((c) => ({ id: c.id, replacedBy: replacerAmong(c.id, becomingIds) })),
    active: after.map((c) => c.id),
    routesAdded: ra.filter((r) => !rbKeys.has(routeKey(r))),
    routesRemoved: rb.filter((r) => !raKeys.has(routeKey(r))),
    topicsAdded: ta.filter((t) => !tb.includes(t)),
    topicsRemoved: tb.filter((t) => !ta.includes(t)),
  }
}

/**
 * The differences of a whole path of periods (for example [1, 2, 3, 2, 5]): one per step, keyed T01, T02..., with
 * restored clauses determined from what the earlier steps of the path delivered. Two consecutive equal periods give
 * an 'unchanged' difference.
 */
export function diffPath(periods: readonly number[]): RequestDiff[] {
  const out: RequestDiff[] = []
  const delivered = new Set<string>()
  let previous = 0
  periods.forEach((p, i) => {
    const d = diffPeriods(previous, p, { key: stepKey(i + 1), previouslyDelivered: delivered })
    out.push(d)
    for (const id of d.active) delivered.add(id)
    previous = p
  })
  return out
}
