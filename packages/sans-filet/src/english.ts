// The ONE place where candidate-facing scenario text is obtained: clause text, clarifications, examples and the
// OpenAPI contract. The frozen scenario (packages/scenario, packages/oracle, acceptance/reference*) is French and
// must not change. `packages/scenario-en` (another work package) will provide the English overlay; until it is
// wired in here, these functions return the French source text unchanged. `OVERLAY` is persisted with every
// emitted request so stubbed text can never be mistaken for translated text.
//
// Nothing here writes a consolidated specification: NET's docs/spec.md and docs/api.md are only rendered in memory
// to extract the clarifications and examples of the clauses a request is about.
import { clauseTextOfSpec, PLATFORM_NET_API_PATH, PLATFORM_SPEC_PATH, platformTicketPath, renderPlatformNetPeriodDocs, renderPlatformPeriodDocs, type PlatformClause } from './bricks.js'
import type { Json } from './util.js'

export const OVERLAY = 'stub: French source text (packages/scenario-en not wired)'

const netDocs = new Map<number, Record<string, string>>()
function docsOf(period: number): Record<string, string> {
  let d = netDocs.get(period)
  if (d === undefined) {
    d = renderPlatformPeriodDocs(period)
    netDocs.set(period, d)
  }
  return d
}
const netTicket = (period: number): string => docsOf(period)[platformTicketPath(period)] ?? ''
const entryPeriod = (c: PlatformClause): number => Number(c.enters.slice(1))

/** `### <id>` section of the NET ticket of the clause's entry period: rule text and example blocks. */
function netSection(c: PlatformClause): { text: string; examples: string } {
  const lines = netTicket(entryPeriod(c)).split('\n')
  const i = lines.findIndex((l) => l === `### ${c.id}` || l.startsWith(`### ${c.id} `))
  if (i < 0) return { text: c.text, examples: '' }
  let j = i + 1
  while (j < lines.length && !(lines[j] as string).startsWith('### ')) j += 1
  const body = lines.slice(i + 1, j).join('\n')
  const e = body.indexOf('Exemples :')
  if (e < 0) return { text: body.trim(), examples: '' }
  return { text: body.slice(0, e).trim(), examples: body.slice(e + 'Exemples :'.length).trim() }
}

/** Full text of a clause, as the request states it. STUB: French. */
export function clauseTextEn(c: PlatformClause): string {
  return netSection(c).text
}

/** Text of a rule as quoted in incident reports and acceptance reports. STUB: French. */
export function ruleTextEn(c: PlatformClause, period: number): string {
  return clauseTextOfSpec(docsOf(period)[PLATFORM_SPEC_PATH] ?? '', c.id) ?? c.text
}

/** One-line headline of a clause (the bullet of the NET ticket). STUB: French. */
export function clauseHeadlineEn(c: PlatformClause): string {
  const l = netTicket(entryPeriod(c)).split('\n').find((x) => x.startsWith(`- ${c.id} — `))
  return l !== undefined ? l.slice(`- ${c.id} — `.length) : (c.text.split(/(?<=[.:])\s/)[0] ?? c.text)
}

/** Clarifications of a clause (bullet list). They exist only in NET's docs/spec.md, never in its tickets. STUB: French. */
export function clauseClarificationsEn(c: PlatformClause, period: number): string {
  const lines = (docsOf(period)[PLATFORM_SPEC_PATH] ?? '').split('\n')
  const i = lines.findIndex((x) => x.trim() === `## ${c.id}`)
  if (i < 0) return ''
  const block: string[] = []
  for (let n = i + 1; n < lines.length && !(lines[n] as string).startsWith('## '); n += 1) block.push(lines[n] as string)
  const p = block.findIndex((x) => x.trim().startsWith('Précisions :'))
  return p < 0 ? '' : block.slice(p + 1).join('\n').trim()
}

/** Example blocks of a clause, computed by the expected model at the clause's ENTRY period. */
export function clauseExamples(c: PlatformClause): string {
  return netSection(c).examples
}

export function operationsOfClause(c: PlatformClause): string[] {
  return [...netSection(c).examples.matchAll(/"op": "([A-Za-z0-9_]+)"/g)].map((m) => m[1] as string)
}

/** Up-to-date examples (expected model at `period`) of the given operations: "Exemples" section of NET's docs/api.md. */
export function currentExamples(period: number, ops: readonly string[]): string {
  const api = docsOf(period)['docs/api.md'] ?? ''
  const start = api.indexOf('\n## Exemples')
  if (start < 0) return ''
  const out: string[] = []
  let keep = false
  for (const l of api.slice(start).split('\n').slice(2)) {
    if (l.startsWith('## ')) break
    const m = /^### `([^`]+)`/.exec(l)
    if (m !== null) keep = ops.includes(m[1] as string)
    if (keep) out.push(l)
  }
  return out.join('\n').trim()
}

const contracts = new Map<number, Json>()
/** OpenAPI contract of a period (parsed). STUB: French descriptions. */
export function contractEn(period: number): Json {
  let c = contracts.get(period)
  if (c === undefined) {
    c = JSON.parse(renderPlatformNetPeriodDocs(period)[PLATFORM_NET_API_PATH] ?? '{}') as Json
    contracts.set(period, c)
  }
  return c
}
