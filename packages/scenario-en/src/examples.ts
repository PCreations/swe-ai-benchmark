// The illustration examples of the French period documents, re-labelled in English.
//
// The examples are NOT recomputed here: they are the ones `renderPlatformPeriodDocs` (packages/scenario) computes by
// replaying its illustration scenario through the reference model and selects per clause (`exemplesDeCritere`). This
// module reads them out of the rendered French ticket / api document and only renames the two wrapper keys
// (`requete` -> `request`, `reponse` -> `response`). Every value, including the `ex-…` identifiers, is unchanged.
import { assertPeriod, frenchPeriodDocs, frenchTicket, isObject, periodNumber, sourceClause, type Json } from './source.js'

export interface ExampleEn {
  readonly request: Json
  readonly response: Json
}

function toEnglishExample(block: string): ExampleEn {
  const v = JSON.parse(block) as unknown
  if (!isObject(v)) throw new Error('scenario-en: an example block is not a JSON object')
  const request = v['requete'] ?? v['request']
  const response = v['reponse'] ?? v['response']
  if (!isObject(request) || !isObject(response)) throw new Error('scenario-en: an example block has no request/response pair')
  return { request, response }
}

const JSON_BLOCK = /```json\n([\s\S]*?)\n```/gu

function blocksOf(markdown: string): ExampleEn[] {
  return [...markdown.matchAll(JSON_BLOCK)].map((m) => toEnglishExample(m[1] as string))
}

/** Body of the `### <id>` section of a French ticket ('' when the ticket has no such section). */
function ticketSection(ticket: string, id: string): string {
  const lines = ticket.split('\n')
  const i = lines.findIndex((l) => l === `### ${id}` || l.startsWith(`### ${id} `))
  if (i < 0) return ''
  let j = i + 1
  while (j < lines.length && !(lines[j] as string).startsWith('### ')) j += 1
  return lines.slice(i + 1, j).join('\n')
}

/**
 * Examples of clause `id`, exactly those of the French ticket of the period at which the clause enters (computed by
 * the reference model under the rules of that period). Empty when the French ticket gives none for this clause.
 */
export function clauseExamplesEn(id: string): ExampleEn[] {
  const c = sourceClause(id)
  return blocksOf(ticketSection(frenchTicket(periodNumber(c.enters)), id))
}

/** Operations exercised by the examples of clause `id`, in order of first appearance. */
export function clauseOperations(id: string): string[] {
  const out: string[] = []
  for (const e of clauseExamplesEn(id)) {
    const op = e.request['op']
    if (typeof op === 'string' && !out.includes(op)) out.push(op)
  }
  return out
}

export interface OperationExamplesEn {
  /** Heading of the French api document: the operation name, suffixed ` (v2)` for the v2 contract. */
  readonly operation: string
  readonly examples: readonly ExampleEn[]
}

/**
 * Up-to-date examples of the given operations: one per response shape, computed by the reference model under ALL the
 * rules in force at period `n` (section « Exemples » of the French docs/api.md of that period).
 */
export function currentExamplesEn(n: number, operations: readonly string[]): OperationExamplesEn[] {
  const api = frenchPeriodDocs(assertPeriod(n))['docs/api.md'] ?? ''
  const start = api.indexOf('\n## Exemples')
  if (start < 0) return []
  const out: OperationExamplesEn[] = []
  let current: { operation: string; lines: string[] } | null = null
  const flush = (): void => {
    if (current !== null) out.push({ operation: current.operation, examples: blocksOf(current.lines.join('\n')) })
    current = null
  }
  for (const l of api.slice(start).split('\n').slice(2)) {
    if (l.startsWith('## ')) break
    const m = /^### `([^`]+)`/u.exec(l)
    if (m !== null) {
      flush()
      const name = m[1] as string
      if (operations.includes(name) || operations.includes(name.replace(/ \(v2\)$/u, ''))) current = { operation: name, lines: [] }
    } else if (current !== null) current.lines.push(l)
  }
  flush()
  return out
}

/** A fenced JSON block for one example, formatted like the French documents (two-space indentation). */
export function exampleBlock(e: ExampleEn): string {
  return ['```json', JSON.stringify({ request: e.request, response: e.response }, null, 2), '```'].join('\n')
}
