// The ONE place where candidate-facing scenario text is obtained: clause text, clarifications, examples, the OpenAPI
// contract and the launch note. The frozen scenario (packages/scenario, packages/oracle, acceptance/reference*) is
// French and is not modified; `packages/scenario-en` is the read-only English overlay, imported here by relative
// path (it must be built: `cd packages/scenario-en && node ../../node_modules/typescript/bin/tsc -p .`).
// `OVERLAY` is persisted with every emitted request.
//
// Nothing here writes a consolidated specification: examples are read by the overlay from documents rendered in
// memory, for the clauses and operations a request is about only.
import {
  clauseClarificationsMarkdownEn,
  clauseExamplesEn,
  clauseHeadlineEn as headlineEn,
  clauseOperations,
  clauseTextEn as textEn,
  currentExamplesEn,
  exampleBlock,
  openapiEn,
  serviceNoteEn,
  verifyOverlay,
} from '../../scenario-en/dist/index.js'

import type { PlatformClause } from './bricks.js'
import type { Json } from './util.js'

export const OVERLAY = 'packages/scenario-en'

/** Problems of the overlay against the clause source in force (missing / stale / orphan translations). */
export function overlayProblems(): string[] {
  return verifyOverlay().map((p) => JSON.stringify(p))
}

/** Full English text of a clause, as requests, incident reports and acceptance reports quote it. */
export const clauseTextEn = (c: PlatformClause): string => textEn(c.id)
export const ruleTextEn = (c: PlatformClause, _period: number): string => textEn(c.id)
/** One-line headline of a clause (first sentence). */
export const clauseHeadlineEn = (c: PlatformClause): string => headlineEn(c.id)
/** Clarifications of a clause, as a bullet list ('' when it has none). NET only gave them in docs/spec.md. */
export const clauseClarificationsEn = (c: PlatformClause, _period: number): string => clauseClarificationsMarkdownEn(c.id).trim()
/** Example blocks of a clause, computed by the expected model at the clause's ENTRY period. */
export const clauseExamples = (c: PlatformClause): string => clauseExamplesEn(c.id).map(exampleBlock).join('\n\n')
export const operationsOfClause = (c: PlatformClause): string[] => clauseOperations(c.id)

/** Up-to-date examples (expected model at `period`) of the given operations. */
export function currentExamples(period: number, ops: readonly string[]): string {
  return currentExamplesEn(period, ops)
    .map((o) => [`### \`${o.operation}\``, '', ...o.examples.map((e) => `${exampleBlock(e)}\n`)].join('\n'))
    .join('\n')
    .trim()
}

/** OpenAPI contract of a period, descriptions in English; with `label` it is titled by request, not by period. */
export function contractEn(period: number, label?: string): Json {
  return openapiEn(period, label === undefined ? {} : { label }) as Json
}

/** Launch note (docs/service.md). The conductor always restores `.env` before a session. */
export function serviceNote(): string {
  return serviceNoteEn({ envFile: true })
}
