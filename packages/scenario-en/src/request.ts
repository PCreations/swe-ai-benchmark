// The English text of a request: what a customer / product owner asks for when the set of rules in force and the
// contract change. It never names a period of the scenario: requests are numbered by step (T01, T02...).
//
// For a one-period advance (and for the first request when it leads to the first period) the request carries the
// same information as the French ticket of that period: the same lists of added / replaced / removed rules, the
// full text of each new rule, and the same examples (read from that ticket, see ./examples.ts).
import { clauseClarificationsMarkdownEn, clauseHeadlineEn, clauseTextEn } from './clauses.js'
import { type RequestDiff, routeKey } from './diff.js'
import { clauseExamplesEn, clauseOperations, currentExamplesEn, exampleBlock } from './examples.js'
import { LABELS_EN as L } from './labels.js'

export interface RequestPaths {
  /** Directory where earlier requests are kept. */
  readonly tracker: string
  readonly api: string
  readonly ui: string
  readonly service: string
}

export const DEFAULT_REQUEST_PATHS: RequestPaths = { tracker: 'tracker/', api: 'docs/api.yaml', ui: 'docs/ui.md', service: 'docs/service.md' }

export interface RequestOptions {
  /**
   * Include the clarifications of each new rule under its text (default true). The French ticket did not carry
   * them (they were only in the consolidated docs/spec.md, which this experiment does not hand out).
   */
  readonly clarifications?: boolean
  /** Include the examples (default true). */
  readonly examples?: boolean
  readonly paths?: Partial<RequestPaths>
}

/** True when the request is a plain one-period step, whose content mirrors the French ticket of period `to`. */
export function isSingleStep(diff: RequestDiff): boolean {
  return diff.to === diff.from + 1
}

/** English text (Markdown) of the request described by `diff`. */
export function renderRequestEn(diff: RequestDiff, options: RequestOptions = {}): string {
  const paths: RequestPaths = { ...DEFAULT_REQUEST_PATHS, ...options.paths }
  const withClarifications = options.clarifications !== false
  const withExamples = options.examples !== false
  const single = isSingleStep(diff)
    const restoredIds = new Set(diff.restored.map((r) => r.id))
  // As in the French ticket: a clause that enters by replacing a clause that leaves is listed under "replaced"
  // (with the clause it replaces), the other entering clauses under "added".
  const enteringIds = new Set(diff.entering)
  const replacedPairs = diff.leaving
    .filter((s) => s.replacedBy !== null && enteringIds.has(s.replacedBy))
    .sort((a, b) => diff.entering.indexOf(a.replacedBy as string) - diff.entering.indexOf(b.replacedBy as string))
  const replacingIds = new Set(replacedPairs.map((s) => s.replacedBy as string))
  const replacing = diff.entering.filter((id) => replacingIds.has(id))
  const added = diff.entering.filter((id) => !replacingIds.has(id))
  const removed = diff.leaving.filter((s) => !replacedPairs.includes(s))
  const newRules = [...added, ...replacing, ...diff.restored.map((r) => r.id)]

  const out: string[] = [L.requestTitle(diff.key), '', L.whatChanges, '']
  const counts = L.counts(added.length, replacedPairs.length, removed.length, diff.restored.length, diff.active.length)
  if (diff.kind === 'initial') out.push(L.firstRequest(diff.active.length))
  else if (diff.kind === 'unchanged') out.push(L.nothingChanges(diff.active.length))
  else out.push(`${diff.kind === 'rollback' ? L.rollbackLead : ''}${L.comparedWithPrevious}${counts}`)
  out.push('', L.whereThingsAre(paths), '', L.rulesAdded, '')
  if (added.length === 0) out.push(L.none)
  for (const id of added) out.push(`- ${id} — ${clauseHeadlineEn(id)}`)
  out.push('', L.rulesReplaced, '')
  if (replacedPairs.length === 0) out.push(L.none)
  for (const s of replacedPairs) out.push(`- ${L.replaces(s.replacedBy as string, s.id)}`)
  if (diff.restored.length > 0) {
    out.push('', L.rulesRestored, '')
    for (const r of diff.restored) out.push(L.restoredLine(r.id, r.because, clauseHeadlineEn(r.id)))
  }
  out.push('', L.rulesRemoved, '')
  if (removed.length === 0) out.push(L.none)
  for (const s of removed) out.push(L.removedLine(s.id, diff.restored.find((r) => r.because === s.id)?.id ?? null, clauseHeadlineEn(s.id)))

  if (diff.routesAdded.length + diff.routesRemoved.length + diff.topicsAdded.length + diff.topicsRemoved.length > 0) {
    out.push('', L.contract, '', L.contractLead(paths.api), '')
    for (const r of diff.routesAdded) out.push(L.routeAdded(routeKey(r)))
    for (const r of diff.routesRemoved) out.push(L.routeRemoved(routeKey(r)))
    for (const t of diff.topicsAdded) out.push(L.topicAdded(t))
    for (const t of diff.topicsRemoved) out.push(L.topicRemoved(t))
  }

  out.push('', L.acceptanceCriteria, '')
  if (newRules.length === 0) out.push(L.noNewRule, '')
  else out.push(single ? L.criteriaWithClauseExamples(paths.service) : L.criteriaWithCurrentExamples, '')
  for (const id of newRules) {
    const tag = restoredIds.has(id) ? L.restoredTag : replacingIds.has(id) ? L.replacesTag(replacedPairs.filter((s) => s.replacedBy === id).map((s) => s.id)) : ''
    out.push(`### ${id}${tag}`, '', clauseTextEn(id), '')
    if (withClarifications) {
      const clar = clauseClarificationsMarkdownEn(id)
      if (clar !== '') out.push(L.clarifications, '', clar, '')
    }
    if (withExamples && single) {
      const examples = clauseExamplesEn(id)
      if (examples.length > 0) {
        out.push(L.examples, '')
        for (const e of examples) out.push(exampleBlock(e), '')
      }
    }
  }
  if (withExamples && !single && diff.kind !== 'unchanged') {
    // Over a jump or a rollback the per-clause examples of the French tickets were computed under other rule sets;
    // the request gives instead the reference model's responses under the rules now in force.
    const ops = [...new Set([...newRules, ...diff.leaving.map((s) => s.id)].flatMap(clauseOperations))].sort()
    const current = currentExamplesEn(diff.to, ops)
    if (current.length > 0) {
      out.push(L.upToDateExamples, '', L.currentExamplesLead(paths.service), '')
      for (const o of current) {
        out.push(`### \`${o.operation}\``, '')
        for (const e of o.examples) out.push(exampleBlock(e), '')
      }
    }
  }
  return `${out.join('\n').trimEnd()}\n`
}
