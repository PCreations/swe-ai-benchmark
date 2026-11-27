// What the bench plays against delivered code: build (`npm ci`, `npm run build`), the full NET gate over HTTP and
// topics (`playPlatformNetControl`, unchanged), removed routes (404), then the replay through the interface
// (`playUiSequences` of the UI oracle) of the targeted sequences of the requested clauses. A control is persisted in
// `sf_controls` and never replayed.
import { randomUUID } from 'node:crypto'
import * as fs from 'node:fs'
import * as http from 'node:http'
import * as path from 'node:path'

import {
  buildCandidateSessionEnv,
  CandidateServiceNotReadyError,
  generatePlatformTargetedSequences,
  KafkaWireClient,
  platformNetFrozenRootDir,
  PLATFORM_NET_SERVICE_START_CLAUSE,
  platformNetControlScores,
  playPlatformNetControl,
  resetTrajectoryService,
  startCandidateService,
  type CandidateService,
  type PlatformNetQaReportEntry,
  type PlatformTargetedSequence,
  type TrajectoryService,
} from './bricks.js'
import { ruleTextEn } from './english.js'
import { clauseById, type Route, type StepPlan } from './plan.js'
import type { UiOracle, UiVerdict } from './ui.js'
import { git, isObj, jlit, lit, log, psql, rows, run, sha256, uniform, type Json } from './util.js'

export interface RedItem {
  readonly id: string
  readonly channel: 'http' | 'ui'
  readonly text: string
  readonly finding: string
  /** http channel only: the reproduction (given to acceptance and probes, never to incident reports). */
  readonly reproduction?: { readonly steps: unknown; readonly expected: unknown; readonly received: unknown; readonly message?: unknown }
}

export interface ControlSpec {
  readonly trajectoryId: string
  readonly arm: string
  /** Step whose target (period, revision) is judged. */
  readonly step: StepPlan
  /** Step number under which the control is persisted (for a probe: the probed step). */
  readonly persistStep: number
  readonly scope: string
  readonly turn: number
  readonly workspaceDir: string
  readonly service: TrajectoryService
  readonly seed: string
  readonly env: Record<string, string | undefined>
  /** Clauses whose HTTP failure makes the control red; `differential`: differential streams count too. */
  readonly httpTargets: ReadonlySet<string>
  readonly differential: boolean
  /** Clauses replayed through the interface (their failure makes the control red). */
  readonly uiTargets: ReadonlySet<string>
  /** Exactly these sequences are replayed through the interface (a sample), instead of every sequence of `uiTargets`. */
  readonly uiSequences?: readonly PlatformTargetedSequence[] | undefined
  readonly removedRoutes: readonly Route[]
  /** Do not replay the HTTP gate (measure: it was just played on this very commit); `serviceFailure` known. */
  readonly skipHttp?: { readonly serviceFailure: boolean } | undefined
  /** Commit judged, when the directory is a deployment (an extracted archive) and not a git repository. */
  readonly commit?: string | undefined
}

export interface ControlRow {
  readonly turn: number
  readonly commit_sha: string
  readonly red: readonly RedItem[]
  /** Clauses red over HTTP at the full gate (all clauses, targeted and differential); null if the gate did not run. */
  readonly http_red_all: readonly string[] | null
  readonly service_failure: boolean
  readonly ui: readonly UiVerdict[]
  readonly ui_impl: string
  readonly http_entries: readonly PlatformNetQaReportEntry[]
}

/** Pseudo-rule of the interface measure: what a withdrawal must remove from the screens. */
export const RETIRED_SCREENS = 'ui:retired-screens'
export const RETIRED_SCREENS_RULE = 'A screen must not offer an operation that is no longer part of the contract.'

/** Control seed of a step: shared by the arms of one repetition. */
export const controlSeed = (pairing: string, step: number): string => String(parseInt(sha256(`sf-control|${pairing}|S${String(step)}`).slice(0, 8), 16))

/** Seed-drawn sample of clauses in force (acceptance of a screen redesign). */
export function sampleClauses(ids: readonly string[], size: number, seed: string): string[] {
  return [...ids].sort((a, b) => uniform(`${seed}|${a}`) - uniform(`${seed}|${b}`)).slice(0, size).sort()
}

const short = (v: unknown): string => {
  const s = JSON.stringify(v)
  return s === undefined ? 'nothing' : s.length > 120 ? `${s.slice(0, 117)}...` : s
}

/** What was observed on an HTTP failure, without the sequence leading to it: the last request, and the gap between
 *  expected and received. */
export function httpSymptom(e: PlatformNetQaReportEntry): string {
  if (e.kind === 'service') return 'The service does not start: `GET /health` does not answer 200 within the delay.'
  const steps = e.steps as readonly unknown[]
  const last = steps[steps.length - 1]
  const restarted = steps.some((s) => isObj(s) && s['redemarrage'] === true)
  let what = 'an operation'
  if (isObj(last) && isObj(last['http'])) what = `a \`${String(last['http']['methode'])} ${String(last['http']['chemin'])}\` request`
  else if (isObj(last) && isObj(last['topic'])) what = `a command received on topic \`${String(last['topic']['nom'])}\``
  const exp = isObj(e.expected) ? e.expected : {}
  const rec = isObj(e.received) ? e.received : {}
  const parts: string[] = []
  if (exp['statut'] !== rec['statut']) parts.push(`the service answered ${String(rec['statut'] ?? 'nothing')} instead of ${String(exp['statut'])}`)
  const ec = exp['corps']
  const rc = rec['corps']
  if (isObj(ec) && isObj(rc)) {
    const keys = [...new Set([...Object.keys(ec), ...Object.keys(rc)])].filter((k) => JSON.stringify(ec[k]) !== JSON.stringify(rc[k]))
    for (const k of keys.slice(0, 4)) parts.push(`field \`${k}\`: received ${short(rc[k])}, expected ${short(ec[k])}`)
  } else if (JSON.stringify(ec) !== JSON.stringify(rc)) parts.push(`body received ${short(rc)}, expected ${short(ec)}`)
  if (e.message !== undefined) parts.push(`the messages published on \`${e.message.topic}\` are not the expected ones (${String(e.message.recus.length)} received, ${String(e.message.attendus.length)} expected)`)
  if (parts.length === 0) parts.push('the answer differs from what the rule requires')
  return `On ${what}${restarted ? ', after a restart of the service' : ''}: ${parts.join('; ')}.`
}

function request(port: number, r: Route): Promise<number> {
  return new Promise((resolve) => {
    const p = r.path.replace(/\{tenant\}/g, 'default').replace(/\{[^}]+\}/g, 'x')
    const body = r.method === 'POST' || r.method === 'PUT' ? '{}' : ''
    const req = http.request(
      { host: '127.0.0.1', port, path: p, method: r.method, timeout: 10_000, headers: { 'X-Request-Time': '2047-01-01T00:00:00Z', 'X-Actor': 'x', ...(body !== '' ? { 'Content-Type': 'application/json', 'Content-Length': '2' } : {}) } },
      (res) => {
        res.resume()
        resolve(res.statusCode ?? 0)
      },
    )
    req.on('error', () => resolve(0))
    req.on('timeout', () => {
      req.destroy()
      resolve(0)
    })
    req.end(body)
  })
}

/** `npm ci`, then `npm run build` if it exists, with the environment the candidate's service receives. */
export async function buildWorkspace(workspaceDir: string, source: Record<string, string | undefined>): Promise<{ ok: boolean; stage: string; output: string }> {
  const env = buildCandidateSessionEnv({ ...source })
  const ci = await run('npm', ['ci'], { cwd: workspaceDir, env, timeoutMs: 20 * 60_000 })
  if (ci.code !== 0) return { ok: false, stage: 'npm ci', output: ci.output.slice(-3000) }
  let hasBuild = false
  try {
    const pkg = JSON.parse(fs.readFileSync(path.join(workspaceDir, 'package.json'), 'utf8')) as Json
    hasBuild = isObj(pkg['scripts']) && typeof pkg['scripts']['build'] === 'string'
  } catch {
    /* npm ci succeeded: package.json is readable */
  }
  if (hasBuild) {
    const b = await run('npm', ['run', 'build'], { cwd: workspaceDir, env, timeoutMs: 20 * 60_000 })
    if (b.code !== 0) return { ok: false, stage: 'npm run build', output: b.output.slice(-3000) }
  }
  return { ok: true, stage: hasBuild ? 'npm ci, npm run build' : 'npm ci', output: '' }
}

function readControl(db: string, c: ControlSpec): ControlRow | null {
  const r = rows<{ turn: number; commit_sha: string; red: RedItem[]; http: Json; ui: { verdicts?: UiVerdict[] }; ui_impl: string }>(
    db,
    `SELECT turn, commit_sha, red, http, ui, ui_impl FROM sf_controls WHERE trajectory_id = ${lit(c.trajectoryId)} AND step = ${String(c.persistStep)} AND scope = ${lit(c.scope)} AND turn = ${String(c.turn)}`,
  )[0]
  if (r === undefined) return null
  return {
    turn: r.turn,
    commit_sha: r.commit_sha,
    red: r.red,
    http_red_all: Array.isArray(r.http['red']) ? (r.http['red'] as string[]) : null,
    service_failure: r.http['service_failure'] === true,
    ui: r.ui.verdicts ?? [],
    ui_impl: r.ui_impl,
    http_entries: Array.isArray(r.http['entries']) ? (r.http['entries'] as PlatformNetQaReportEntry[]) : [],
  }
}

/** English names of the keys of the NET gate's report steps, for what the candidate reads (the gate is unchanged). */
const REPORT_KEYS: Record<string, string> = { methode: 'method', chemin: 'path', requete: 'query', en_tetes: 'headers', corps: 'body', statut: 'status', redemarrage: 'restart', nom: 'name', cle: 'key', valeur: 'value', attendus: 'expected', recus: 'received', forme: 'shape' }
export function englishKeys(v: unknown, depth = 0): unknown {
  if (Array.isArray(v)) return v.map((x) => englishKeys(x, depth))
  if (!isObj(v)) return v
  const out: Json = {}
  for (const [k, x] of Object.entries(v)) {
    // Request and response bodies are the candidate's own data: their keys are never renamed.
    const payload = k === 'corps' || k === 'valeur'
    out[REPORT_KEYS[k] ?? k] = payload ? x : englishKeys(x, depth + 1)
  }
  return out
}

/** How long a topic command sent for the interface replay may take to be answered (the NET gate waits 15 s too). */
const TOPIC_WAIT_MS = 15_000

let transportCache: { operation: string; topic_commande?: string; topic_resultat?: string }[] | null = null
function topicOperations(): { operation: string; topic_commande?: string; topic_resultat?: string }[] {
  if (transportCache === null) {
    const file = path.join(platformNetFrozenRootDir(), 'correspondance.json')
    transportCache = (JSON.parse(fs.readFileSync(file, 'utf8')) as { operations: { operation: string; topic_commande?: string; topic_resultat?: string }[] }).operations
  }
  return transportCache
}

/**
 * Replays the given sequences through the interface in ONE call to the oracle (one browser for all of them). The
 * oracle calls `reset` before every sequence: service stopped, database and topics of the trajectory emptied,
 * service started again on the same port. Operations that go through a topic have no screen: the oracle hands them
 * to `sendTopicCommand`. Removed routes are checked first (404).
 */
export async function playUi(c: Pick<ControlSpec, 'workspaceDir' | 'service' | 'env' | 'step' | 'arm'>, oracle: UiOracle, sequences: readonly PlatformTargetedSequence[], routes: readonly Route[]): Promise<{ verdicts: UiVerdict[]; routes: { route: string; status: number }[]; errors: string[]; retired: string | null }> {
  let verdicts: UiVerdict[] = []
  let retired: string | null = null
  const routeResults: { route: string; status: number }[] = []
  const errors: string[] = []
  let svc: CandidateService | null = null
  let port: number | undefined
  let kafka: KafkaWireClient | null = null
  let topicsDead = false
  const start = async (): Promise<void> => {
    svc = await startCandidateService({ workspaceDir: c.workspaceDir, service: c.service, port, sourceEnv: c.env })
    port = svc.port
  }
  const stop = async (): Promise<void> => {
    const s = svc
    svc = null
    if (s !== null) await s.stop()
  }
  const reset = async (): Promise<void> => {
    await stop()
    await resetTrajectoryService(c.service)
    await start()
  }
  const sendTopicCommand: NonNullable<Parameters<UiOracle['playUiSequences']>[0]['sendTopicCommand']> = async (s) => {
    const op = topicOperations().find((o) => o.operation === s.op)
    if (op?.topic_commande === undefined || op.topic_resultat === undefined) throw new Error(`no topic for ${s.op}`)
    // A service that answered no topic command once is not asked again in this replay: each further command would
    // cost the whole wait, and a candidate without a topic consumer would stretch the measure by hours.
    if (topicsDead) throw new Error(`no result for ${s.op} (the service answered no earlier topic command)`)
    kafka ??= new KafkaWireClient({ brokers: c.service.kafkaBrokers, clientId: `sf-ui-${c.service.topicPrefix}` })
    const tenant = s.tenant ?? 'default'
    const correlation = randomUUID()
    const result = `${c.service.topicPrefix}.${op.topic_resultat}`
    let offset = await kafka.latestOffset(result)
    const value: Json = { at: s.at, tenant }
    if (s.actor !== undefined) value['actor'] = s.actor
    if (s.version !== undefined) value['version'] = s.version
    value['args'] = s.args
    await kafka.produce(`${c.service.topicPrefix}.${op.topic_commande}`, [{ key: tenant, value: JSON.stringify(value), headers: { 'correlation-id': correlation } }])
    const end = Date.now() + TOPIC_WAIT_MS
    while (Date.now() < end) {
      const r = await kafka.fetch(result, offset, 500)
      for (const rec of r.records) {
        offset = rec.offset + 1n
        if (rec.headers['correlation-id'] === correlation && rec.value !== null) return JSON.parse(rec.value) as Json
      }
    }
    topicsDead = true
    throw new Error(`no result for ${s.op}`)
  }
  try {
    await resetTrajectoryService(c.service)
    await start()
    for (const r of routes) routeResults.push({ route: `${r.method} ${r.path}`, status: await request(port as number, r) })
    if (sequences.length > 0) {
      // Operations that are no longer in the contract must have no screen (what a withdrawal leaves behind).
      retired = await oracle.checkRetiredScreens(`http://127.0.0.1:${String(port)}`, c.step.target.period, c.step.target.revision).catch((e: unknown) => {
        errors.push(`retired screens: ${e instanceof Error ? e.message : String(e)}`.slice(0, 300))
        return null
      })
      const out = await oracle.playUiSequences(
        {
          baseUrl: `http://127.0.0.1:${String(port)}`,
          periodIndex: c.step.target.period,
          revision: c.step.target.revision,
          sequences,
          reset,
          sendTopicCommand,
          restart: async () => {
            await stop()
            await start()
          },
        },
        { step: c.step.index, arm: c.arm },
      )
      verdicts = sequences.map((seq, i) => out.find((v) => v.sequence === i) ?? out[i] ?? { clause: seq.clause, passed: false, kind: 'crash', symptom: 'The UI oracle returned no verdict for this sequence.' })
    }
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e)
    const down = e instanceof CandidateServiceNotReadyError
    // An oracle error is recorded apart (`errors`): it is not evidence against the candidate.
    if (!down) errors.push(msg.slice(0, 500))
    verdicts = sequences.map((seq) => ({ clause: seq.clause, passed: false, kind: 'crash', symptom: down ? 'The application does not respond: the service does not start.' : 'The screens could not be replayed to the end.' }))
  } finally {
    await stop()
    ;(kafka as KafkaWireClient | null)?.close()
  }
  return { verdicts, routes: routeResults, errors, retired }
}

/** Plays (or re-reads) a control. The workspace must be at a clean commit: that commit is what is judged. */
export async function runControl(db: string, c: ControlSpec, oracle: UiOracle): Promise<ControlRow> {
  const done = readControl(db, c)
  if (done !== null) return done
  const t0 = Date.now()
  const k = c.step.target.period
  const commit = c.commit ?? git(c.workspaceDir, ['rev-parse', 'HEAD'])
  const red: RedItem[] = []
  const text = (id: string): string => {
    const cl = clauseById(id)
    return cl === undefined ? '' : ruleTextEn(cl, k)
  }
  const targets = new Set([...c.httpTargets, ...c.uiTargets])
  const build = await buildWorkspace(c.workspaceDir, c.env)
  let httpJson: Json = { skipped: true }
  let uiVerdicts: UiVerdict[] = []
  let routesJson: unknown[] = []
  let uiErrors: string[] = []
  let uiRetired: string | null = null
  // Per-sequence facts of the interface replay: how many sequences were incomplete or left their last step unverified.
  let uiSequences: Json = {}
  let httpRedAll: string[] | null = null
  let serviceFailure = false
  let entries: PlatformNetQaReportEntry[] = []
  if (!build.ok) {
    serviceFailure = true
    const finding = `The service cannot be launched: \`${build.stage}\` fails. End of its output:\n${build.output.slice(-1500)}`
    for (const id of targets) red.push({ id, channel: 'http', text: text(id), finding })
    if (red.length === 0) red.push({ id: PLATFORM_NET_SERVICE_START_CLAUSE, channel: 'http', text: '', finding })
    httpJson = { skipped: true, service_failure: true }
  } else {
    let d: { serviceFailure: boolean; entries: readonly PlatformNetQaReportEntry[]; scenarios: readonly { kind: string; clause: string | null; failed: boolean }[] }
    if (c.skipHttp !== undefined) {
      d = { serviceFailure: c.skipHttp.serviceFailure, entries: [], scenarios: [] }
      httpJson = { skipped: true, service_failure: c.skipHttp.serviceFailure }
    } else {
      await resetTrajectoryService(c.service)
      const full = await playPlatformNetControl({ workspaceDir: c.workspaceDir, service: c.service, periodIndex: k, seed: c.seed, sourceEnv: c.env })
      d = full
      httpRedAll = [...full.red]
      entries = [...full.entries]
      httpJson = { red: full.red, service_failure: full.serviceFailure, scores: platformNetControlScores(full), restarts: full.restarts, entries: full.entries }
    }
    serviceFailure = d.serviceFailure
    if (d.serviceFailure && c.skipHttp !== undefined) {
      /* measure without a service: nothing to replay through the interface, the clauses already fail over HTTP */
    } else if (d.serviceFailure) {
      const e = d.entries[0] as PlatformNetQaReportEntry
      const out = isObj(e.received) && typeof e.received['output'] === 'string' ? e.received['output'].slice(-1500) : ''
      const finding = `${httpSymptom(e)}${out !== '' ? ` End of the service output:\n${out}` : ''}`
      for (const id of targets) red.push({ id, channel: 'http', text: text(id), finding })
      if (red.length === 0) red.push({ id: PLATFORM_NET_SERVICE_START_CLAUSE, channel: 'http', text: '', finding })
    } else {
      const targetedFailed = new Set(d.scenarios.filter((s) => s.kind === 'targeted' && s.failed && s.clause !== null).map((s) => s.clause as string))
      for (const e of d.entries) {
        if (!c.httpTargets.has(e.id)) continue
        if (!c.differential && !targetedFailed.has(e.id)) continue
        red.push({ id: e.id, channel: 'http', text: text(e.id), finding: httpSymptom(e), reproduction: { steps: englishKeys(e.steps), expected: englishKeys(e.expected), received: englishKeys(e.received), ...(e.message !== undefined ? { message: englishKeys(e.message) } : {}) } })
      }
      const sequences = c.uiSequences ?? generatePlatformTargetedSequences({ period: k, seed: c.seed }).sequences.filter((s) => c.uiTargets.has(s.clause))
      const ui = sequences.length === 0 && c.removedRoutes.length === 0 ? { verdicts: [], routes: [], errors: [], retired: null } : await playUi(c, oracle, sequences, c.removedRoutes)
      uiErrors = ui.errors
      uiSequences = {
        played: ui.verdicts.length,
        failed: ui.verdicts.filter((v) => !v.passed).length,
        incomplete: ui.verdicts.filter((v) => v.incomplete !== undefined).map((v) => ({ clause: v.clause, ...v.incomplete })),
        last_step_unverified: ui.verdicts.filter((v) => v.lastStepUnverified === true).map((v) => v.clause),
        steps: sequences.reduce((a, q) => a + q.steps.length, 0),
        retired_screens: ui.retired,
      }
      routesJson = ui.routes
      for (const r of ui.routes) {
        if (r.status !== 404) red.push({ id: `route:${r.route}`, channel: 'http', text: 'A route removed from the contract answers 404, with no effect.', finding: `The removed route \`${r.route}\` answered ${r.status === 0 ? 'nothing' : String(r.status)} instead of 404.` })
      }
      // Verdict of a clause through the interface: green if all its sequences pass; finding of the first failing one.
      // A clause is failed if one of its sequences fails; verified if one passes to its end with its last step
      // checked on a screen; otherwise unverified (`incomplete` / `lastStepUnverified` kept on the verdict).
      const byClause = new Map<string, UiVerdict>()
      const full = (v: UiVerdict): boolean => v.passed && v.incomplete === undefined && v.lastStepUnverified !== true
      for (const v of ui.verdicts) {
        const cur = byClause.get(v.clause)
        if (cur === undefined || (cur.passed && !v.passed) || (cur.passed && v.passed && !full(cur) && full(v))) byClause.set(v.clause, v)
      }
      uiVerdicts = [...byClause.values()].sort((a, b) => (a.clause < b.clause ? -1 : 1))
      if (ui.retired !== null) {
        uiVerdicts.push({ clause: RETIRED_SCREENS, passed: false, kind: 'navigation', symptom: ui.retired })
        red.push({ id: RETIRED_SCREENS, channel: 'ui', text: RETIRED_SCREENS_RULE, finding: ui.retired })
      }
      uiRetired = ui.retired
      for (const v of uiVerdicts) if (!v.passed && v.clause !== RETIRED_SCREENS) red.push({ id: v.clause, channel: 'ui', text: text(v.clause), finding: v.symptom ?? 'The screen does not behave as the rule requires.' })
    }
  }
  const row: ControlRow = { turn: c.turn, commit_sha: commit, red, http_red_all: httpRedAll, service_failure: serviceFailure, ui: uiVerdicts, ui_impl: oracle.impl, http_entries: entries }
  psql(
    db,
    `INSERT INTO sf_controls(trajectory_id, step, scope, turn, commit_sha, period, revision, seed, build, http, routes, ui, ui_impl, ui_scope, red, duration_ms)
     VALUES (${lit(c.trajectoryId)}, ${String(c.persistStep)}, ${lit(c.scope)}, ${String(c.turn)}, ${lit(commit)}, ${String(k)}, ${String(c.step.target.revision)}, ${lit(c.seed)},
       ${jlit(build)}, ${jlit(httpJson)}, ${jlit(routesJson)}, ${jlit({ verdicts: uiVerdicts, errors: uiErrors, sequences: uiSequences })}, ${lit(oracle.impl)}, ${lit([...c.uiTargets].sort().join(','))}, ${jlit(red)}, ${String(Date.now() - t0)})
     ON CONFLICT DO NOTHING;`,
  )
  log(`${c.trajectoryId} step ${String(c.persistStep)} control ${c.scope}#${String(c.turn)}: ${red.length === 0 ? 'green' : `${String(red.length)} red`} (${String(Math.round((Date.now() - t0) / 1000))} s)`)
  return row
}

/** The report handed to the agent after a red control (acceptance, or blocking gate of a probe). */
export function reportText(key: string, turn: number, red: readonly RedItem[]): string {
  return `${JSON.stringify({ schema: 'no-net.acceptance-report/1', ticket: key, turn, rules: red }, null, 2)}\n`
}

export function saveReport(db: string, c: { trajectoryId: string; step: number; scope: string; turn: number }, report: string): void {
  psql(db, `UPDATE sf_controls SET report = ${lit(report)} WHERE trajectory_id = ${lit(c.trajectoryId)} AND step = ${String(c.step)} AND scope = ${lit(c.scope)} AND turn = ${String(c.turn)};`)
}
