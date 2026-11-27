// Ce que le banc joue contre le code livre : construction (`npm ci`, `npm run build`), porte NET complete par
// HTTP et par les topics (`playPlatformNetControl`, inchangee), routes retirees (404), puis rejeu par l'interface
// (`playUiSequences` du lot B) des sequences ciblees des clauses demandees. Un controle est persiste dans
// `sf_controls` et jamais rejoue.
import * as fs from 'node:fs'
import * as http from 'node:http'
import * as path from 'node:path'

import {
  buildCandidateSessionEnv,
  CandidateServiceNotReadyError,
  generatePlatformTargetedSequences,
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
import { ruleText } from './demande.js'
import { clauseById, type Route, type StepPlan } from './plan.js'
import type { UiOracle, UiVerdict } from './ui.js'
import { git, isObj, jlit, lit, log, psql, rows, run, sha256, uniform, type Json } from './util.js'

export interface RedItem {
  readonly id: string
  readonly canal: 'http' | 'interface'
  readonly texte: string
  readonly constat: string
  /** Canal http seulement : la reproduction (transmise a la recette et aux sondes, jamais aux signalements). */
  readonly reproduction?: { readonly etapes: unknown; readonly attendu: unknown; readonly recu: unknown; readonly message?: unknown }
}

export interface ControlSpec {
  readonly trajectoryId: string
  readonly arm: string
  readonly step: StepPlan
  readonly scope: string
  readonly turn: number
  readonly workspaceDir: string
  readonly service: TrajectoryService
  readonly seed: string
  readonly env: Record<string, string | undefined>
  /** Clauses dont un echec par HTTP rend le controle rouge ; `differential` : les flux differentiels comptent aussi. */
  readonly httpTargets: ReadonlySet<string>
  readonly differential: boolean
  /** Clauses rejouees par l'interface (leur echec rend le controle rouge). */
  readonly uiTargets: ReadonlySet<string>
  readonly removedRoutes: readonly Route[]
  /** Ne rejoue pas la porte HTTP (mesure : elle vient d'etre jouee sur ce meme commit) ; `serviceFailure` connu. */
  readonly skipHttp?: { readonly serviceFailure: boolean } | undefined
}

export interface ControlRow {
  readonly turn: number
  readonly commit_sha: string
  readonly red: readonly RedItem[]
  /** Clauses rouges par HTTP a la porte complete (toutes clauses, cible et differentiel) ; null si la porte n'a pas tourne. */
  readonly http_red_all: readonly string[] | null
  readonly service_failure: boolean
  readonly ui: readonly UiVerdict[]
  readonly ui_impl: string
  readonly http_entries: readonly PlatformNetQaReportEntry[]
}

/** Graine de controle d'une etape : commune aux bras d'une meme repetition. */
export const controlSeed = (pairing: string, step: number): string => String(parseInt(sha256(`sf-controle|${pairing}|E${String(step)}`).slice(0, 8), 16))

/** Echantillon, tire par graine, de clauses en vigueur (recette d'une refonte d'ecrans). */
export function sampleClauses(ids: readonly string[], size: number, seed: string): string[] {
  return [...ids].sort((a, b) => uniform(`${seed}|${a}`) - uniform(`${seed}|${b}`)).slice(0, size).sort()
}

const short = (v: unknown): string => {
  const s = JSON.stringify(v)
  return s === undefined ? 'rien' : s.length > 120 ? `${s.slice(0, 117)}...` : s
}

/** Constat d'un echec par HTTP, sans la sequence qui y mene : la derniere requete, et l'ecart entre attendu et recu. */
export function httpSymptom(e: PlatformNetQaReportEntry): string {
  if (e.kind === 'service') return "Le service ne démarre pas : `GET /health` ne répond pas 200 dans le délai."
  const steps = e.steps as readonly unknown[]
  const last = steps[steps.length - 1]
  const restarted = steps.some((s) => isObj(s) && s['redemarrage'] === true)
  let quoi = 'une opération'
  if (isObj(last) && isObj(last['http'])) quoi = `une requête \`${String(last['http']['methode'])} ${String(last['http']['chemin'])}\``
  else if (isObj(last) && isObj(last['topic'])) quoi = `une commande reçue sur le topic \`${String(last['topic']['nom'])}\``
  const exp = isObj(e.expected) ? e.expected : {}
  const rec = isObj(e.received) ? e.received : {}
  const parts: string[] = []
  if (exp['statut'] !== rec['statut']) parts.push(`le service a répondu ${String(rec['statut'] ?? 'sans réponse')} au lieu de ${String(exp['statut'])}`)
  const ec = exp['corps']
  const rc = rec['corps']
  if (isObj(ec) && isObj(rc)) {
    const keys = [...new Set([...Object.keys(ec), ...Object.keys(rc)])].filter((k) => JSON.stringify(ec[k]) !== JSON.stringify(rc[k]))
    for (const k of keys.slice(0, 4)) parts.push(`champ \`${k}\` : reçu ${short(rc[k])}, attendu ${short(ec[k])}`)
  } else if (JSON.stringify(ec) !== JSON.stringify(rc)) parts.push(`corps reçu ${short(rc)}, attendu ${short(ec)}`)
  if (e.message !== undefined) parts.push(`les messages publiés sur \`${e.message.topic}\` ne sont pas ceux attendus (${String(e.message.recus.length)} reçu(s), ${String(e.message.attendus.length)} attendu(s))`)
  if (parts.length === 0) parts.push('la réponse diffère de celle que la règle demande')
  return `Sur ${quoi}${restarted ? ', après un redémarrage du service' : ''} : ${parts.join(' ; ')}.`
}

function request(port: number, r: Route): Promise<number> {
  return new Promise((resolve) => {
    const p = r.chemin.replace(/\{tenant\}/g, 'default').replace(/\{[^}]+\}/g, 'x')
    const body = r.methode === 'POST' || r.methode === 'PUT' ? '{}' : ''
    const req = http.request(
      { host: '127.0.0.1', port, path: p, method: r.methode, timeout: 10_000, headers: { 'X-Request-Time': '2047-01-01T00:00:00Z', 'X-Actor': 'x', ...(body !== '' ? { 'Content-Type': 'application/json', 'Content-Length': '2' } : {}) } },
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

/** `npm ci`, puis `npm run build` s'il existe, avec l'environnement que recoit le service du candidat. */
export async function buildWorkspace(workspaceDir: string, source: Record<string, string | undefined>): Promise<{ ok: boolean; stage: string; output: string }> {
  const env = buildCandidateSessionEnv({ ...source })
  const ci = await run('npm', ['ci'], { cwd: workspaceDir, env, timeoutMs: 20 * 60_000 })
  if (ci.code !== 0) return { ok: false, stage: 'npm ci', output: ci.output.slice(-3000) }
  let hasBuild = false
  try {
    const pkg = JSON.parse(fs.readFileSync(path.join(workspaceDir, 'package.json'), 'utf8')) as Json
    hasBuild = isObj(pkg['scripts']) && typeof pkg['scripts']['build'] === 'string'
  } catch {
    /* npm ci a reussi : package.json lisible */
  }
  if (hasBuild) {
    const b = await run('npm', ['run', 'build'], { cwd: workspaceDir, env, timeoutMs: 20 * 60_000 })
    if (b.code !== 0) return { ok: false, stage: 'npm run build', output: b.output.slice(-3000) }
  }
  return { ok: true, stage: hasBuild ? 'npm ci, npm run build' : 'npm ci', output: '' }
}

function readControl(db: string, c: { trajectoryId: string; step: StepPlan; scope: string; turn: number }): ControlRow | null {
  const r = rows<{ turn: number; commit_sha: string; red: RedItem[]; http: Json; ui: UiVerdict[]; ui_impl: string }>(
    db,
    `SELECT turn, commit_sha, red, http, ui, ui_impl FROM sf_controls WHERE trajectory_id = ${lit(c.trajectoryId)} AND step = ${String(c.step.index)} AND scope = ${lit(c.scope)} AND turn = ${String(c.turn)}`,
  )[0]
  if (r === undefined) return null
  const ui = (r.ui as unknown as { verdicts?: UiVerdict[] }).verdicts ?? []
  return { turn: r.turn, commit_sha: r.commit_sha, red: r.red, http_red_all: Array.isArray(r.http['red']) ? (r.http['red'] as string[]) : null, service_failure: r.http['service_failure'] === true, ui, ui_impl: r.ui_impl, http_entries: Array.isArray(r.http['entries']) ? (r.http['entries'] as PlatformNetQaReportEntry[]) : [] }
}

/** Rejoue par l'interface les sequences donnees, une par une, chacune depuis un etat vide (base et topics remis a zero). */
async function playUi(c: ControlSpec, oracle: UiOracle, sequences: readonly PlatformTargetedSequence[], routes: readonly Route[]): Promise<{ verdicts: UiVerdict[]; routes: { route: string; statut: number }[]; errors: string[] }> {
  const verdicts: UiVerdict[] = []
  const routeResults: { route: string; statut: number }[] = []
  const errors: string[] = []
  let svc: CandidateService | null = null
  let port: number | undefined
  const start = async (): Promise<void> => {
    svc = await startCandidateService({ workspaceDir: c.workspaceDir, service: c.service, port, sourceEnv: c.env })
    port = svc.port
  }
  const stop = async (): Promise<void> => {
    const s = svc
    svc = null
    if (s !== null) await s.stop()
  }
  try {
    if (routes.length > 0) {
      await resetTrajectoryService(c.service)
      await start()
      for (const r of routes) routeResults.push({ route: `${r.methode} ${r.chemin}`, statut: await request(port as number, r) })
      await stop()
    }
    for (const seq of sequences) {
      try {
        await resetTrajectoryService(c.service)
        await start()
        const out = await oracle.playUiSequences(
          {
            baseUrl: `http://127.0.0.1:${String(port)}`,
            periodIndex: c.step.target.periode,
            revision: c.step.target.revision,
            sequences: [seq],
            restart: async () => {
              await stop()
              await start()
            },
          },
          { step: c.step.index, arm: c.arm },
        )
        const v = out.find((x) => x.clause === seq.clause) ?? out[0]
        verdicts.push(v ?? { clause: seq.clause, passed: false, kind: 'crash', symptom: "L'oracle d'interface n'a rendu aucun verdict pour cette séquence." })
      } catch (e) {
        const msg = e instanceof Error ? e.message : String(e)
        if (e instanceof CandidateServiceNotReadyError) verdicts.push({ clause: seq.clause, passed: false, kind: 'crash', symptom: "L'application ne répond pas : le service ne démarre pas." })
        else {
          errors.push(`${seq.clause}#${String(seq.index)} : ${msg.slice(0, 300)}`)
          verdicts.push({ clause: seq.clause, passed: false, kind: 'crash', symptom: "L'écran n'a pas pu être rejoué jusqu'au bout." })
        }
      } finally {
        await stop()
      }
    }
  } finally {
    await stop()
  }
  return { verdicts, routes: routeResults, errors }
}

/** Joue (ou relit) un controle. L'espace doit etre a un commit propre : c'est ce commit qui est juge. */
export async function runControl(db: string, c: ControlSpec, oracle: UiOracle): Promise<ControlRow> {
  const done = readControl(db, c)
  if (done !== null) return done
  const t0 = Date.now()
  const k = c.step.target.periode
  const commit = git(c.workspaceDir, ['rev-parse', 'HEAD'])
  const red: RedItem[] = []
  const text = (id: string): string => {
    const cl = clauseById(id)
    return cl === undefined ? '' : ruleText(cl, k)
  }
  const build = await buildWorkspace(c.workspaceDir, c.env)
  let httpJson: Json = { skipped: true }
  let uiVerdicts: UiVerdict[] = []
  let routesJson: unknown[] = []
  let uiErrors: string[] = []
  let httpRedAll: string[] | null = null
  let serviceFailure = false
  let entries: PlatformNetQaReportEntry[] = []
  if (!build.ok) {
    serviceFailure = true
    const constat = `Le service ne peut pas être lancé : \`${build.stage}\` échoue. Fin de sa sortie :\n${build.output.slice(-1500)}`
    for (const id of new Set([...c.httpTargets, ...c.uiTargets])) red.push({ id, canal: 'http', texte: text(id), constat })
    if (red.length === 0) red.push({ id: PLATFORM_NET_SERVICE_START_CLAUSE, canal: 'http', texte: '', constat })
    httpJson = { skipped: true, service_failure: true }
  } else {
    let d: { serviceFailure: boolean; red: readonly string[]; entries: readonly PlatformNetQaReportEntry[]; scenarios: readonly { kind: string; clause: string | null; failed: boolean }[] }
    if (c.skipHttp !== undefined) {
      d = { serviceFailure: c.skipHttp.serviceFailure, red: [], entries: [], scenarios: [] }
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
      /* mesure sans service : rien a rejouer par l'interface, les clauses sont deja en echec par HTTP */
    } else if (d.serviceFailure) {
      const e = d.entries[0] as PlatformNetQaReportEntry
      const out = isObj(e.received) && typeof e.received['output'] === 'string' ? e.received['output'].slice(-1500) : ''
      const constat = `${httpSymptom(e)}${out !== '' ? ` Fin de la sortie du service :\n${out}` : ''}`
      for (const id of new Set([...c.httpTargets, ...c.uiTargets])) red.push({ id, canal: 'http', texte: text(id), constat })
      if (red.length === 0) red.push({ id: PLATFORM_NET_SERVICE_START_CLAUSE, canal: 'http', texte: e.text, constat })
    } else {
      const targetedFailed = new Set(d.scenarios.filter((s) => s.kind === 'targeted' && s.failed && s.clause !== null).map((s) => s.clause as string))
      for (const e of d.entries) {
        if (!c.httpTargets.has(e.id)) continue
        if (!c.differential && !targetedFailed.has(e.id)) continue
        red.push({ id: e.id, canal: 'http', texte: text(e.id), constat: httpSymptom(e), reproduction: { etapes: e.steps, attendu: e.expected, recu: e.received, ...(e.message !== undefined ? { message: e.message } : {}) } })
      }
      const sequences = generatePlatformTargetedSequences({ period: k, seed: c.seed }).sequences.filter((s) => c.uiTargets.has(s.clause))
      const ui = await playUi(c, oracle, sequences, c.removedRoutes)
      uiErrors = ui.errors
      routesJson = ui.routes
      for (const r of ui.routes) {
        if (r.statut !== 404) red.push({ id: `route:${r.route}`, canal: 'http', texte: 'Une route retirée du contrat répond 404, sans effet.', constat: `La route retirée \`${r.route}\` a répondu ${r.statut === 0 ? 'sans réponse' : String(r.statut)} au lieu de 404.` })
      }
      // Verdict d'une clause par l'interface : verte si toutes ses sequences passent ; constat de la premiere en echec.
      const byClause = new Map<string, UiVerdict>()
      for (const v of ui.verdicts) {
        const cur = byClause.get(v.clause)
        if (cur === undefined || (cur.passed && !v.passed)) byClause.set(v.clause, v)
      }
      uiVerdicts = [...byClause.values()].sort((a, b) => (a.clause < b.clause ? -1 : 1))
      for (const v of uiVerdicts) if (!v.passed) red.push({ id: v.clause, canal: 'interface', texte: text(v.clause), constat: v.symptom ?? "L'écran ne se comporte pas comme la règle le demande." })
    }
  }
  const row: ControlRow = { turn: c.turn, commit_sha: commit, red, http_red_all: httpRedAll, service_failure: serviceFailure, ui: uiVerdicts, ui_impl: oracle.impl, http_entries: entries }
  psql(
    db,
    `INSERT INTO sf_controls(trajectory_id, step, scope, turn, commit_sha, period, revision, seed, build, http, routes, ui, ui_impl, ui_scope, red, duration_ms)
     VALUES (${lit(c.trajectoryId)}, ${String(c.step.index)}, ${lit(c.scope)}, ${String(c.turn)}, ${lit(commit)}, ${String(k)}, ${String(c.step.target.revision)}, ${lit(c.seed)},
       ${jlit(build)}, ${jlit(httpJson)}, ${jlit(routesJson)}, ${jlit({ verdicts: uiVerdicts, errors: uiErrors })}, ${lit(oracle.impl)}, ${lit([...c.uiTargets].sort().join(','))}, ${jlit(red)}, ${String(Date.now() - t0)})
     ON CONFLICT DO NOTHING;`,
  )
  log(`${c.trajectoryId} etape ${String(c.step.index)} controle ${c.scope}#${String(c.turn)} : ${red.length === 0 ? 'vert' : `${String(red.length)} rouge(s)`} (${String(Math.round((Date.now() - t0) / 1000))} s)`)
  return row
}

/** Le rapport transmis au candidat apres un controle rouge (recette ou porte bloquante d'une sonde). */
export function reportText(key: string, turn: number, red: readonly RedItem[]): string {
  return `${JSON.stringify({ schema: 'sans-filet.recette/1', ticket: key, tour: turn, regles: red.map((r) => ({ id: r.id, canal: r.canal, texte: r.texte, constat: r.constat, ...(r.reproduction !== undefined ? { reproduction: r.reproduction } : {}) })) }, null, 2)}\n`
}

export function saveReport(db: string, c: { trajectoryId: string; step: number; scope: string; turn: number }, report: string): void {
  psql(db, `UPDATE sf_controls SET report = ${lit(report)} WHERE trajectory_id = ${lit(c.trajectoryId)} AND step = ${String(c.step)} AND scope = ${lit(c.scope)} AND turn = ${String(c.turn)};`)
}
