#!/usr/bin/env node
// ─────────────────────────────────────────────────────────────────────────────
// @bench/ui-oracle — CALIBRATION of the UI oracle against the reference UI.
//
//   green       the targeted sequences of every active clause, replayed through
//               the reference UI in front of the reference service, are green;
//   mutants     with the model deprived of one clause behind the same screens,
//               the UI oracle sees the gap for that clause;
//   defects     UI defects injected in the reference UI are each detected;
//   determinism two runs give the same verdicts.
//
//   node dist/calibration/calibrate.js green   --period 6 [--revision 0] [--backend net|memory] [--per-clause 1] [--seed s1] [--out file.json]
//   node dist/calibration/calibrate.js mutants --period 6 [--revision 0] [--clauses P6.R1,P6.R2 | --count 2] [--out file.json]
//   node dist/calibration/calibrate.js defects --period 12 [--revision 0] [--out file.json]
//   node dist/calibration/calibrate.js determinism --period 8 [--revision 0] [--out file.json]
//
// Backends: `net` is the reference service `servePlatformNet` (PostgreSQL and
// Kafka required: `eval "$(tools/sans-filet/up.sh)"`); `memory` is the same
// model served from memory (model-server.ts), the only one that can serve a
// model deprived of a clause. No model call anywhere.
// ─────────────────────────────────────────────────────────────────────────────
import { execFileSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import * as fs from 'node:fs'
import * as net from 'node:net'
import * as path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

import { KafkaWireClient, servePlatformNet, type PlatformNetServer } from '../../../activities/dist/index.js'
import { PLATFORM_CLAUSES } from '../../../oracle/dist/index.js'
import { generatePlatformTargetedSequences, platformClausesWithout, type PlatformTargetedSequence } from '../../../scenario/dist/index.js'
import { playUiSequences, type UiVerdict } from '../driver.js'
import type { UiSequence, UiStep } from '../plan.js'
import { uiMap, type UiMap } from '../ui-map.js'
import { serveModel, type ModelServer } from './model-server.js'

type Json = Record<string, unknown>

const HERE = path.dirname(fileURLToPath(import.meta.url))
const REPO = path.resolve(HERE, '..', '..', '..', '..')

/** Defects the reference UI can carry (acceptance/reference-ui, `defects` of /app/config.json). */
export const UI_DEFECTS = [
  'stale-detail',
  'wrong-money-format',
  'silent-error',
  'no-confirmation',
  'button-never-disabled',
  'full-page-navigation',
  'broken-deep-link',
  'wrong-actor',
  'context-not-kept',
  'retired-screen-kept',
] as const

interface ReferenceUi {
  url: string
  stop(): Promise<void>
}
type ServeReferenceUi = (o: { upstream: string; map: UiMap; defects?: string[]; port?: number }) => Promise<ReferenceUi>
async function referenceUiServer(): Promise<ServeReferenceUi> {
  const mod = (await import(pathToFileURL(path.join(REPO, 'acceptance', 'reference-ui', 'server.mjs')).href)) as { serveReferenceUi: ServeReferenceUi }
  return mod.serveReferenceUi
}

/* ═══════════════════════════════════════════════════════════ backends */

interface Backend {
  readonly url: string
  reset(): Promise<void>
  sendTopicCommand(step: UiStep): Promise<Json>
  stop(): Promise<void>
}

async function memoryBackend(period: number, clauses?: Parameters<typeof serveModel>[0]['clauses']): Promise<Backend> {
  const model: ModelServer = await serveModel({ period, ...(clauses !== undefined ? { clauses } : {}) })
  return {
    url: model.url,
    reset: async () => model.reset(),
    sendTopicCommand: async (s) => model.applyTopicStep({ op: s.op, args: { ...s.args }, at: s.at, ...(s.tenant !== undefined ? { tenant: s.tenant } : {}), ...(s.actor !== undefined ? { actor: s.actor } : {}), ...(s.version !== undefined ? { version: s.version } : {}) }),
    stop: () => model.stop(),
  }
}

function freePort(): Promise<number> {
  return new Promise((ok, ko) => {
    const s = net.createServer()
    s.once('error', ko)
    s.listen(0, '127.0.0.1', () => {
      const a = s.address()
      const p = typeof a === 'object' && a !== null ? a.port : 0
      s.close(() => ok(p))
    })
  })
}

/** The reference service `servePlatformNet`, on its own database and topics, emptied before every sequence. */
async function netBackend(period: number): Promise<Backend> {
  const pgHost = process.env['PGHOST'] ?? '/var/run/postgresql'
  const brokers = process.env['KAFKA_BROKERS'] ?? '127.0.0.1:9092'
  const database = `ui_oracle_p${String(period)}_${String(process.pid)}`
  const psql = (db: string, sql: string): string => execFileSync('psql', ['-tAqX', '-v', 'ON_ERROR_STOP=1', '-h', pgHost, '-d', db, '-c', sql], { encoding: 'utf8' })
  psql('postgres', `DROP DATABASE IF EXISTS ${database}`)
  psql('postgres', `CREATE DATABASE ${database}`)
  const databaseUrl = `postgresql:///${database}?host=${encodeURIComponent(pgHost)}`
  const topicsFile = JSON.parse(fs.readFileSync(path.join(REPO, 'acceptance', 'reference-platform-net', 'topics.json'), 'utf8')) as { topics: Array<{ nom: string }> }
  const topics = topicsFile.topics.map((t) => `${database}.${t.nom}`)
  const transport = JSON.parse(fs.readFileSync(path.join(REPO, 'acceptance', 'reference-platform-net', 'correspondance.json'), 'utf8')) as {
    operations: Array<{ operation: string; topic_commande?: string; topic_resultat?: string }>
  }
  const kafka = new KafkaWireClient({ brokers, clientId: `ui-oracle-${database}` })
  await kafka.createTopics(topics)
  const port = await freePort()
  let server: PlatformNetServer | null = null
  const start = async (): Promise<void> => {
    server = await servePlatformNet({ period, port, databaseUrl, kafkaBrokers: brokers })
  }
  await start()
  return {
    url: `http://127.0.0.1:${String(port)}`,
    reset: async () => {
      await server?.stop()
      server = null
      psql(database, 'DROP TABLE IF EXISTS platform_net_journal, platform_net_outbox, platform_net_offsets')
      for (const t of topics) await kafka.deleteAllRecords(t)
      await start()
    },
    sendTopicCommand: async (s) => {
      const op = transport.operations.find((o) => o.operation === s.op)
      if (op?.topic_commande === undefined || op.topic_resultat === undefined) throw new Error(`no topic for ${s.op}`)
      const tenant = s.tenant ?? 'default'
      const correlation = randomUUID()
      const result = `${database}.${op.topic_resultat}`
      let offset = await kafka.latestOffset(result)
      const value: Json = { at: s.at, tenant }
      if (s.actor !== undefined) value['actor'] = s.actor
      if (s.version !== undefined) value['version'] = s.version
      value['args'] = s.args
      await kafka.produce(`${database}.${op.topic_commande}`, [{ key: tenant, value: JSON.stringify(value), headers: { 'correlation-id': correlation } }])
      const end = Date.now() + 30_000
      while (Date.now() < end) {
        const r = await kafka.fetch(result, offset, 500)
        for (const rec of r.records) {
          offset = rec.offset + 1n
          if (rec.headers['correlation-id'] === correlation && rec.value !== null) return JSON.parse(rec.value) as Json
        }
      }
      throw new Error(`no result for ${s.op}`)
    },
    stop: async () => {
      await server?.stop()
      await kafka.deleteTopics(topics).catch(() => undefined)
      kafka.close()
      try {
        psql('postgres', `DROP DATABASE IF EXISTS ${database} WITH (FORCE)`)
      } catch {
        /* left behind: named after this process */
      }
    },
  }
}

/* ═══════════════════════════════════════════════════════════ runs */

const asUi = (s: PlatformTargetedSequence): UiSequence => ({ clause: s.clause, steps: s.steps as unknown as UiStep[] })

interface RunOptions {
  period: number
  revision: number
  sequences: readonly UiSequence[]
  backend: Backend
  defects?: string[]
  /** Build the screens for this period instead of the service's (defect `retired-screen-kept`). */
  uiPeriod?: number
  stopAtFirstFailure?: boolean
  checkRetiredScreens?: boolean
}

async function run(o: RunOptions): Promise<{ verdicts: UiVerdict[]; ms: number }> {
  const serve = await referenceUiServer()
  const ui = await serve({ upstream: o.backend.url, map: uiMap(o.uiPeriod ?? o.period, o.revision), defects: o.defects ?? [] })
  const t = Date.now()
  try {
    const out: UiVerdict[] = []
    const batch = o.stopAtFirstFailure === true ? 1 : o.sequences.length
    for (let i = 0; i < o.sequences.length; i += batch) {
      const verdicts = await playUiSequences({
        baseUrl: ui.url,
        periodIndex: o.period,
        revision: o.revision,
        sequences: o.sequences.slice(i, i + batch),
        reset: () => o.backend.reset(),
        sendTopicCommand: (s) => o.backend.sendTopicCommand(s),
        checkRetiredScreens: o.checkRetiredScreens ?? true,
      })
      out.push(...verdicts.map((v) => ({ ...v, sequence: (v.sequence ?? 0) + i })))
      if (o.stopAtFirstFailure === true && verdicts.some((v) => !v.passed)) break
    }
    return { verdicts: out, ms: Date.now() - t }
  } finally {
    await ui.stop()
  }
}

function summary(verdicts: readonly UiVerdict[]): Json {
  return {
    sequences: verdicts.length,
    passed: verdicts.filter((v) => v.passed).length,
    failed: verdicts.filter((v) => !v.passed).length,
    incomplete: verdicts.filter((v) => v.incomplete !== undefined).length,
    last_step_unverified: verdicts.filter((v) => v.lastStepUnverified === true).length,
    steps_played: verdicts.reduce((a, v) => a + (v.played ?? 0), 0),
    steps_skipped: verdicts.reduce((a, v) => a + (v.skipped ?? 0), 0),
  }
}

/** Clauses of which no sequence had its last step verified through a screen. */
function unverifiedClauses(verdicts: readonly UiVerdict[]): string[] {
  const all = [...new Set(verdicts.map((v) => v.clause))]
  return all.filter((c) => verdicts.filter((v) => v.clause === c).every((v) => v.lastStepUnverified === true || v.incomplete !== undefined))
}

async function green(period: number, revision: number, backendName: string, seed: string, perClause: number): Promise<Json> {
  const all = generatePlatformTargetedSequences({ period, seed }).sequences
  // `--per-clause n`: the first n sequences of each clause (0: all of them).
  const rank = new Map<string, number>()
  const sequences = all.filter((s) => {
    const k = rank.get(s.clause) ?? 0
    rank.set(s.clause, k + 1)
    return perClause === 0 || k < perClause
  })
  const backend = backendName === 'net' ? await netBackend(period) : await memoryBackend(period)
  try {
    const r = await run({ period, revision, sequences: sequences.map(asUi), backend })
    return {
      mode: 'green',
      period,
      revision,
      backend: backendName,
      seed,
      sequences_per_clause: perClause === 0 ? 'all' : perClause,
      sequences_available: all.length,
      clauses: new Set(sequences.map((s) => s.clause)).size,
      steps: sequences.reduce((a, s) => a + s.steps.length, 0),
      ...summary(r.verdicts),
      green: r.verdicts.every((v) => v.passed),
      duration_ms: r.ms,
      clauses_not_verified_by_a_screen: unverifiedClauses(r.verdicts),
      failures: r.verdicts.filter((v) => !v.passed),
      incomplete_sequences: r.verdicts.filter((v) => v.incomplete !== undefined).map((v) => ({ clause: v.clause, sequence: v.sequence, ...v.incomplete })),
    }
  } finally {
    await backend.stop()
  }
}

/** The model deprived of `clause` behind the reference UI: does the UI oracle fail one of the clause's sequences? */
async function mutant(period: number, revision: number, clause: string, seed: string): Promise<Json> {
  const sequences = generatePlatformTargetedSequences({ period, seed, clause }).sequences
  const backend = await memoryBackend(period, platformClausesWithout([clause]))
  try {
    const r = await run({ period, revision, sequences: sequences.map(asUi), backend, checkRetiredScreens: false })
    const failed = r.verdicts.filter((v) => !v.passed)
    return {
      clause,
      period,
      revision,
      sequences: sequences.length,
      discriminating: sequences.filter((s) => s.discriminating).length,
      detected: failed.length > 0,
      duration_ms: r.ms,
      verdicts: r.verdicts,
    }
  } finally {
    await backend.stop()
  }
}

async function mutants(period: number, revision: number, clauses: string[] | null, count: number, seed: string): Promise<Json> {
  const active = [...new Set(generatePlatformTargetedSequences({ period, seed }).sequences.map((s) => s.clause))]
  // By default: the clauses that enter at this period first, then the older ones.
  const entering = PLATFORM_CLAUSES.filter((c) => c.enters === `P${String(period)}` && active.includes(c.id)).map((c) => c.id)
  const chosen = clauses ?? [...entering, ...active.filter((c) => !entering.includes(c))].slice(0, count)
  const results: Json[] = []
  for (const c of chosen) results.push(await mutant(period, revision, c, seed))
  return { mode: 'mutants', period, revision, seed, tried: results.length, detected: results.filter((r) => r['detected'] === true).length, results }
}

async function defects(period: number, revision: number, seed: string, only: string[] | null): Promise<Json> {
  const sequences = generatePlatformTargetedSequences({ period, seed }).sequences.map(asUi)
  const results: Json[] = []
  for (const d of only ?? UI_DEFECTS) {
    const backend = await memoryBackend(period)
    try {
      const kept = d === 'retired-screen-kept'
      const t = Date.now()
      const r = await run({
        period,
        revision,
        // A short sample is enough for the screens check; the other defects stop at the first failing sequence.
        sequences: kept ? sequences.slice(0, 1) : sequences,
        backend,
        defects: kept ? [] : [d],
        ...(kept ? { uiPeriod: Math.min(24, period + 4) } : {}),
        stopAtFirstFailure: true,
      })
      const first = r.verdicts.find((v) => !v.passed)
      results.push({ defect: d, detected: first !== undefined, sequences_played: r.verdicts.length, kind: first?.kind ?? null, symptom: first?.symptom ?? null, duration_ms: Date.now() - t })
    } finally {
      await backend.stop()
    }
  }
  return { mode: 'defects', period, revision, seed, tried: results.length, detected: results.filter((r) => r['detected'] === true).length, results }
}

async function determinism(period: number, revision: number, seed: string): Promise<Json> {
  const sequences = generatePlatformTargetedSequences({ period, seed }).sequences
  const once = async (): Promise<string> => {
    const out: unknown[] = []
    const g = await memoryBackend(period)
    try {
      out.push((await run({ period, revision, sequences: sequences.map(asUi), backend: g })).verdicts)
    } finally {
      await g.stop()
    }
    // A model deprived of a clause, and a UI defect: failing verdicts must be identical too.
    const clause = sequences.find((s) => s.discriminating)?.clause ?? sequences[0]?.clause ?? 'P1.R1'
    out.push((await mutant(period, revision, clause, seed))['verdicts'])
    const d = await memoryBackend(period)
    try {
      out.push((await run({ period, revision, sequences: sequences.map(asUi).slice(0, 12), backend: d, defects: ['silent-error'] })).verdicts)
    } finally {
      await d.stop()
    }
    return JSON.stringify(out)
  }
  const a = await once()
  const b = await once()
  const va = JSON.parse(a) as UiVerdict[][]
  return {
    mode: 'determinism',
    period,
    revision,
    seed,
    identical: a === b,
    verdicts_compared: va.reduce((n, x) => n + x.length, 0),
    failing_verdicts_compared: va.reduce((n, x) => n + x.filter((v) => !v.passed).length, 0),
  }
}

/* ═══════════════════════════════════════════════════════════ CLI */

async function main(): Promise<void> {
  const argv = process.argv.slice(2)
  const mode = argv[0] ?? ''
  const arg = (name: string, fallback: string): string => {
    const i = argv.indexOf(`--${name}`)
    return i >= 0 && i + 1 < argv.length ? (argv[i + 1] as string) : fallback
  }
  const period = Number(arg('period', '1').replace(/^P/iu, ''))
  const revision = Number(arg('revision', '0').replace(/^R/iu, ''))
  const seed = arg('seed', 's1')
  const list = (name: string): string[] | null => {
    const v = arg(name, '')
    return v === '' ? null : v.split(',')
  }
  let result: Json
  if (mode === 'green') result = await green(period, revision, arg('backend', 'net'), seed, Number(arg('per-clause', '0')))
  else if (mode === 'mutants') result = await mutants(period, revision, list('clauses'), Number(arg('count', '1')), seed)
  else if (mode === 'defects') result = await defects(period, revision, seed, list('only'))
  else if (mode === 'determinism') result = await determinism(period, revision, seed)
  else {
    process.stderr.write('usage: calibrate.js green|mutants|defects|determinism --period Pn [--revision Rk] [...]\n')
    process.exit(2)
  }
  const text = `${JSON.stringify(result, null, 2)}\n`
  const out = arg('out', '')
  if (out !== '') {
    fs.mkdirSync(path.dirname(path.resolve(out)), { recursive: true })
    fs.writeFileSync(out, text)
  }
  const { failures: _f, results: _r, incomplete_sequences: _i, ...head } = result
  process.stdout.write(`${JSON.stringify(head)}\n`)
  const ok = mode === 'green' ? result['green'] === true : mode === 'determinism' ? result['identical'] === true : result['detected'] === result['tried']
  process.exit(ok ? 0 : 1)
}

if (process.argv[1] !== undefined && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((e: unknown) => {
    process.stderr.write(`${e instanceof Error ? (e.stack ?? e.message) : String(e)}\n`)
    process.exit(2)
  })
}
