// Read-only access to the frozen French sources this overlay translates. Nothing here writes anything, and no
// source file is modified: the clause source comes from the compiled `@bench/oracle`, the period documents from the
// compiled `@bench/scenario`, and the OpenAPI contracts from the frozen root, after a checksum check against its
// MANIFEST.json.
import { createHash } from 'node:crypto'
import * as fs from 'node:fs'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'

import { platformClauses, type PlatformClause } from '../../oracle/dist/index.js'
import { platformTicketPath, renderPlatformPeriodDocs } from '../../scenario/dist/index.js'

export type Json = Record<string, unknown>
export type { PlatformClause }

/** Number of periods of the scenario. */
export const PERIOD_COUNT = 24

export const isObject = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v)

/** SHA-256 (hex) of a source text, UTF-8: the fingerprint stored next to each translation. */
export function sourceFingerprint(text: string): string {
  return createHash('sha256').update(text, 'utf8').digest('hex')
}

/** Directory of this package (works from `dist/` as well as from `src/`). */
export const PACKAGE_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
/** Root of the bench repository. */
export const BENCH_ROOT = path.resolve(PACKAGE_DIR, '..', '..')
/** Frozen F-PLATFORM-NET reference root (contracts, MANIFEST). */
export const FROZEN_NET_ROOT = path.join(BENCH_ROOT, 'acceptance', 'reference-platform-net')

/** The French clause source, in source order. */
export function sourceClauses(): readonly PlatformClause[] {
  return platformClauses
}

export function sourceClause(id: string): PlatformClause {
  const c = platformClauses.find((x) => x.id === id)
  if (c === undefined) throw new Error(`scenario-en: unknown clause ${id}`)
  return c
}

/** 'P7' -> 7. */
export function periodNumber(p: string): number {
  const m = /^P(\d{1,2})$/.exec(p)
  if (m === null) throw new Error(`scenario-en: not a period: ${p}`)
  return Number(m[1])
}

export function assertPeriod(n: number, min = 1): number {
  if (!Number.isInteger(n) || n < min || n > PERIOD_COUNT) throw new Error(`scenario-en: period ${String(n)} outside ${String(min)}..${String(PERIOD_COUNT)}`)
  return n
}

/** Clauses in force at period `n` (none at 0), in source order. A clause is in force on [enters, exits[. */
export function activeClauses(n: number): PlatformClause[] {
  if (n <= 0) return []
  return platformClauses.filter((c) => periodNumber(c.enters) <= n && (c.exits === null || periodNumber(c.exits) > n))
}

const docsCache = new Map<number, Record<string, string>>()
/** The French period documents of period `n` (rendered in memory by `@bench/scenario`, never written). */
export function frenchPeriodDocs(n: number): Record<string, string> {
  let d = docsCache.get(n)
  if (d === undefined) {
    d = renderPlatformPeriodDocs(assertPeriod(n))
    docsCache.set(n, d)
  }
  return d
}

/** The French ticket of period `n` (`docs/tickets/Pnn.md`). */
export function frenchTicket(n: number): string {
  return frenchPeriodDocs(n)[platformTicketPath(n)] ?? ''
}

const pnn = (n: number): string => `P${String(n).padStart(2, '0')}`

const contractCache = new Map<number, string>()
/** Raw text of the frozen OpenAPI contract of period `n`, after verification of its checksum in MANIFEST.json. */
export function frozenContractText(n: number): string {
  assertPeriod(n)
  let t = contractCache.get(n)
  if (t !== undefined) return t
  const rel = `contracts/${pnn(n)}.openapi.json`
  const buf = fs.readFileSync(path.join(FROZEN_NET_ROOT, ...rel.split('/')))
  const manifest = JSON.parse(fs.readFileSync(path.join(FROZEN_NET_ROOT, 'MANIFEST.json'), 'utf8')) as unknown
  const files = isObject(manifest) && Array.isArray(manifest['files']) ? (manifest['files'] as unknown[]) : []
  const entry = files.find((x) => isObject(x) && x['path'] === rel)
  if (!isObject(entry)) throw new Error(`scenario-en: ${rel} is not listed in MANIFEST.json`)
  if (entry['sha256'] !== createHash('sha256').update(buf).digest('hex')) throw new Error(`scenario-en: checksum of ${rel} differs from MANIFEST.json`)
  t = buf.toString('utf8')
  contractCache.set(n, t)
  return t
}

/** Parsed frozen contract of period `n` (a fresh object on every call). */
export function frozenContract(n: number): Json {
  return JSON.parse(frozenContractText(n)) as Json
}
