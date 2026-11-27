// English text of the clauses and of their clarifications.
//
// Each translation is stored in `data/` with the SHA-256 of the French text it was made from. A translation is only
// served while that fingerprint still matches the source: a clause whose French text changed, or a clause with no
// translation, raises `TranslationError` instead of silently serving stale or French text.
import * as fs from 'node:fs'
import * as path from 'node:path'

import { PACKAGE_DIR, isObject, sourceClause, sourceClauses, sourceFingerprint, type PlatformClause } from './source.js'

export class TranslationError extends Error {
  constructor(
    readonly kind: 'missing' | 'stale',
    readonly what: string,
  ) {
    super(
      kind === 'missing'
        ? `scenario-en: no English translation for ${what}`
        : `scenario-en: the French source of ${what} changed since it was translated (fingerprint mismatch); update data/ and its source_sha256`,
    )
    this.name = 'TranslationError'
  }
}

interface ClauseEntry {
  readonly source_sha256: string
  readonly en: string
}

function readData(file: string, key: string): Record<string, unknown> {
  const doc = JSON.parse(fs.readFileSync(path.join(PACKAGE_DIR, 'data', file), 'utf8')) as unknown
  if (!isObject(doc) || !isObject(doc[key])) throw new Error(`scenario-en: data/${file} has no "${key}" object`)
  return doc[key]
}

let clauseData: Record<string, unknown> | undefined
let clarificationData: Record<string, unknown> | undefined
const clauseTable = (): Record<string, unknown> => (clauseData ??= readData('clauses.en.json', 'clauses'))
const clarificationTable = (): Record<string, unknown> => (clarificationData ??= readData('clarifications.en.json', 'clarifications'))

/** Ids of the clauses that have a stored translation (whether or not it is still current). */
export function translatedClauseIds(): string[] {
  return Object.keys(clauseTable())
}

/**
 * English text of clause `id` (`Pn.Rk`): a faithful translation of the `text` field of the clause source.
 * Throws `TranslationError` when the clause has no translation or when its French text changed since.
 */
export function clauseTextEn(id: string): string {
  return textOf(sourceClause(id))
}

function textOf(c: PlatformClause): string {
  const e = clauseTable()[c.id]
  if (!isObject(e) || typeof e['en'] !== 'string' || typeof e['source_sha256'] !== 'string') throw new TranslationError('missing', `clause ${c.id}`)
  const entry = e as unknown as ClauseEntry
  if (entry.source_sha256 !== sourceFingerprint(c.text)) throw new TranslationError('stale', `clause ${c.id}`)
  return entry.en
}

/**
 * First sentence of a text, at most 160 characters: the same cut as the bullet of the French period ticket
 * (`premierePhrase` in packages/scenario/src/f-platform-docs.ts), applied to the English text.
 */
export function firstSentence(text: string): string {
  const s = text.replace(/\s+/gu, ' ').trim()
  const m = /^(.{1,160}?[.;:])(\s|$)/u.exec(s)
  return m !== null ? (m[1] as string) : s.slice(0, 160)
}

/** One-line headline of clause `id`, as listed in a request. */
export function clauseHeadlineEn(id: string): string {
  return firstSentence(clauseTextEn(id))
}

export interface ClarificationEn {
  /** Reference of the settled question (`Q60`, `T70-03`, `N-02`...), as in the source. */
  readonly question: string
  readonly text: string
}

/**
 * English clarifications of clause `id` (the `precisions` of the clause source, which the French documents print
 * under « Précisions : » in docs/spec.md), in source order. Translations are keyed by the fingerprint of the French
 * sentence, so a changed or new French clarification raises `TranslationError`.
 */
export function clauseClarificationsEn(id: string): ClarificationEn[] {
  return clarificationsOf(sourceClause(id))
}

function clarificationsOf(c: PlatformClause): ClarificationEn[] {
  const out: ClarificationEn[] = []
  for (const p of c.precisions ?? []) {
    const e = clarificationTable()[sourceFingerprint(p.texte)]
    if (!isObject(e) || typeof e['en'] !== 'string') throw new TranslationError('missing', `clarification ${p.question} of clause ${c.id} (new or changed French text)`)
    out.push({ question: p.question, text: e['en'] })
  }
  return out
}

/** The clarifications of clause `id` as a Markdown bullet list (`- (Q60) ...`), or '' when it has none. */
export function clauseClarificationsMarkdownEn(id: string): string {
  return clauseClarificationsEn(id)
    .map((p) => `- (${p.question}) ${p.text}`)
    .join('\n')
}

export interface OverlayProblem {
  readonly kind: 'missing' | 'stale' | 'orphan'
  readonly what: string
}

/**
 * Checks the whole overlay against a clause source (by default the current one): every clause and every
 * clarification has a current translation, and no stored clause translation points at a clause that no longer
 * exists. Returns the problems (empty when the overlay is complete and current).
 */
export function verifyOverlay(clauses: readonly PlatformClause[] = sourceClauses()): OverlayProblem[] {
  const problems: OverlayProblem[] = []
  const ids = new Set<string>()
  for (const c of clauses) {
    ids.add(c.id)
    for (const read of [(): unknown => textOf(c), (): unknown => clarificationsOf(c)]) {
      try {
        read()
      } catch (e) {
        if (e instanceof TranslationError) problems.push({ kind: e.kind, what: e.what })
        else throw e
      }
    }
  }
  for (const id of translatedClauseIds()) if (!ids.has(id)) problems.push({ kind: 'orphan', what: `clause ${id}` })
  return problems
}
