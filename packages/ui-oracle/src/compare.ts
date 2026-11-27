// ─────────────────────────────────────────────────────────────────────────────
// @bench/ui-oracle — reading a screen region back into a model response.
//
// The driver takes a snapshot of a region (label/value pairs and tables, found
// by role and accessible name) and this module converts it back, through the
// UI map, into the shape of the model's response, then compares it with the
// expected response. A difference is reported as (label, expected text, shown
// text) so that the verdict can be phrased from the user's point of view.
// ─────────────────────────────────────────────────────────────────────────────
import { formatValue, normalizeText, parseValue, type FormatContext } from './formats.js'
import type { UiMap, UiResult, UiResultField, UiResultTable } from './ui-map.js'

export interface RegionTable {
  readonly name: string
  readonly headers: readonly string[]
  readonly rows: ReadonlyArray<readonly string[]>
}

/** What is visible in one region of the page. */
export interface RegionSnapshot {
  readonly heading: string | null
  /** Label/value pairs, in document order. */
  readonly pairs: ReadonlyArray<readonly [string, string]>
  readonly tables: readonly RegionTable[]
}

export interface Difference {
  /** What differs, in screen vocabulary: 'the field "Status"', 'the table "Transfers"'. */
  readonly what: string
  readonly expected: string
  readonly shown: string
  /** The difference comes from the map (a response field it does not know), not from the screen. */
  readonly oracle?: boolean
}

type Json = Record<string, unknown>
const isObject = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v)

export function readPath(object: unknown, path: string): unknown {
  if (path === '') return object
  let v: unknown = object
  for (const k of path.split('.')) {
    if (!isObject(v)) return undefined
    v = v[k]
  }
  return v
}

function canonical(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(canonical).join(',')}]`
  if (isObject(v)) {
    return `{${Object.keys(v)
      .sort()
      .map((k) => `${JSON.stringify(k)}:${canonical(v[k])}`)
      .join(',')}}`
  }
  return JSON.stringify(v) ?? 'null'
}

function currencyOf(field: UiResultField, owner: unknown): string {
  const sibling = field.currencyFrom !== undefined ? readPath(owner, field.currencyFrom) : undefined
  return typeof sibling === 'string' ? sibling : (field.currency ?? 'EUR')
}

function ctxOf(map: UiMap, field: UiResultField, owner: unknown): FormatContext {
  return { formats: map.formats, enums: map.enums, ...(field.format === 'money' ? { currency: currencyOf(field, owner) } : {}) }
}

/** The text the screen must show for a value (the reference rendering). */
export function expectedText(map: UiMap, field: UiResultField, value: unknown, owner: unknown): string {
  return formatValue(value, field.format, ctxOf(map, field, owner))
}

/** Does a shown text stand for the expected value? Reads the text back and compares the VALUE. */
function cellMatches(map: UiMap, field: UiResultField, shown: string, value: unknown, owner: unknown): boolean {
  const ctx = ctxOf(map, field, owner)
  const parsed = parseValue(shown, field.format, ctx)
  if (parsed.ok) {
    if (parsed.currency !== undefined && parsed.currency !== ctx.currency) return false
    // A `text` cell is compared as text: the model may answer a number or a boolean there.
    if (field.format === 'text' && typeof value !== 'string' && value !== null) return parsed.value === normalizeText(String(value))
    if (typeof value === 'string' && typeof parsed.value === 'string') return parsed.value === normalizeText(value)
    return canonical(parsed.value) === canonical(value)
  }
  // Not in the format's shape: accepted only when the VALUE itself is not in the shape the format writes
  // (the screen then shows it as is).
  const raw = formatValue(value, field.format, ctx)
  return raw === String(value) && normalizeText(shown) === normalizeText(raw)
}

function tableDifference(map: UiMap, spec: UiResultTable, name: string, rows: readonly unknown[], shown: RegionTable | undefined): Difference | null {
  const what = `the table "${name}"`
  if (shown === undefined) return { what, expected: `a table with ${String(rows.length)} row(s)`, shown: 'no such table' }
  const headers = spec.columns.map((c) => c.label)
  if (shown.headers.map(normalizeText).join(' | ') !== headers.map(normalizeText).join(' | ')) {
    return { what: `the column headers of ${what}`, expected: headers.join(' | '), shown: shown.headers.join(' | ') }
  }
  if (shown.rows.length !== rows.length) return { what: `the number of rows of ${what}`, expected: String(rows.length), shown: String(shown.rows.length) }
  for (let i = 0; i < rows.length; i += 1) {
    const row = rows[i]
    const cells = shown.rows[i] ?? []
    for (let j = 0; j < spec.columns.length; j += 1) {
      const col = spec.columns[j] as UiResultField
      const value = spec.scalar ? row : readPath(row, col.path)
      const text = cells[j] ?? ''
      const ok = value === undefined ? normalizeText(text) === '' : cellMatches(map, col, text, value, row)
      if (!ok) {
        return {
          what: `row ${String(i + 1)}, column "${col.label}" of ${what}`,
          expected: value === undefined ? 'an empty cell' : expectedText(map, col, value, row),
          shown: text === '' ? 'an empty cell' : text,
        }
      }
    }
  }
  return null
}

/** Every leaf path of a response ("a.b", arrays as "a[]"), without `ok`. */
function leaves(v: unknown, prefix: string, out: Set<string>): void {
  if (Array.isArray(v)) {
    out.add(`${prefix}[]`)
    for (const x of v) if (isObject(x)) leaves(x, `${prefix}[]`, out)
    return
  }
  if (isObject(v)) {
    for (const [k, x] of Object.entries(v)) leaves(x, prefix === '' ? k : `${prefix}.${k}`, out)
    return
  }
  out.add(prefix)
}

function covered(result: UiResult): Set<string> {
  const out = new Set<string>()
  for (const f of result.fields) out.add(f.path)
  for (const t of result.tables) {
    const base = t.parent !== undefined ? `${t.parent.path}[].${t.path}` : t.path
    out.add(`${base}[]`)
    for (const c of t.columns) if (c.path !== '') out.add(c.format.startsWith('list:') ? `${base}[].${c.path}[]` : `${base}[].${c.path}`)
  }
  return out
}

/**
 * Compares what a region shows with a successful response. Returns the first
 * difference, or null when the region shows exactly the response.
 */
export function compareResult(map: UiMap, result: UiResult, shown: RegionSnapshot, response: Json): Difference | null {
  // 1. The map must know every field of the response (otherwise the oracle cannot vouch for the screen).
  const known = covered(result)
  const present = new Set<string>()
  leaves(response, '', present)
  present.delete('ok')
  for (const p of present) {
    if (!known.has(p)) return { what: `the response field "${p}"`, expected: 'a field of the UI map', shown: 'no screen field for it', oracle: true }
  }
  // 2. Scalar fields: each one present in the response is shown once, with its value; nothing else is shown.
  const pairs = new Map<string, string>()
  for (const [label, text] of shown.pairs) {
    const l = normalizeText(label)
    if (pairs.has(l)) return { what: `the field "${label}"`, expected: 'shown once', shown: 'shown several times' }
    pairs.set(l, text)
  }
  for (const f of result.fields) {
    const value = readPath(response, f.path)
    const text = pairs.get(normalizeText(f.label))
    pairs.delete(normalizeText(f.label))
    const what = `the field "${f.label}"`
    if (value === undefined) {
      if (text !== undefined) return { what, expected: 'not shown', shown: text }
      continue
    }
    const owner = f.path.includes('.') ? readPath(response, f.path.slice(0, f.path.lastIndexOf('.'))) : response
    if (text === undefined) return { what, expected: expectedText(map, f, value, owner), shown: 'not shown' }
    if (!cellMatches(map, f, text, value, owner)) return { what, expected: expectedText(map, f, value, owner), shown: text }
  }
  for (const [label, text] of pairs) return { what: `the field "${label}"`, expected: 'not shown', shown: text }
  // 3. Tables.
  const tables = new Map<string, RegionTable>()
  for (const t of shown.tables) {
    const n = normalizeText(t.name)
    if (tables.has(n)) return { what: `the table "${t.name}"`, expected: 'shown once', shown: 'shown several times' }
    tables.set(n, t)
  }
  const check = (spec: UiResultTable, name: string, rows: unknown): Difference | null => {
    const got = tables.get(normalizeText(name))
    tables.delete(normalizeText(name))
    if (!Array.isArray(rows)) return got === undefined ? null : { what: `the table "${name}"`, expected: 'not shown', shown: `a table with ${String(got.rows.length)} row(s)` }
    return tableDifference(map, spec, name, rows, got)
  }
  for (const spec of result.tables) {
    if (spec.parent === undefined) {
      const d = check(spec, spec.name, readPath(response, spec.path))
      if (d !== null) return d
      continue
    }
    const parents = readPath(response, spec.parent.path)
    if (!Array.isArray(parents)) continue
    for (const p of parents) {
      const d = check(spec, spec.name.replace('{key}', String(readPath(p, spec.parent.key))), readPath(p, spec.path))
      if (d !== null) return d
    }
  }
  for (const [, t] of tables) return { what: `the table "${t.name}"`, expected: 'not shown', shown: `a table with ${String(t.rows.length)} row(s)` }
  return null
}

/** The error code of a refusal, in either contract form. */
export function errorCode(response: Json): string {
  const e = response['error']
  return typeof e === 'string' ? e : isObject(e) && typeof e['code'] === 'string' ? e['code'] : ''
}

/** The message the screen must show for a refusal. */
export function errorMessage(map: UiMap, response: Json): string {
  return map.errors[errorCode(response)] ?? map.errorUnknown
}
