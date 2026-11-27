// La boucle d'une trajectoire : pour chaque etape du chemin — demande, QA exploratoire en parallele, decoupage,
// une livraison par ticket, recette (3 corrections au plus), mesure complete non transmise, tirage des incidents,
// cloture, puis instantane et sondes de dette. Chaque sous-etape est persistee avant la suivante et n'est jamais
// rejouee : relancer la meme commande reprend la ou l'arret a eu lieu.
import { execFileSync } from 'node:child_process'
import * as fs from 'node:fs'
import * as http from 'node:http'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'

import {
  prepareCandidateServiceSession,
  provisionTrajectoryService,
  releaseTrajectoryService,
  resetTrajectoryService,
  startCandidateService,
  type CandidateService,
  type TrajectoryService,
} from './bricks.js'
import { event, head, lockTrajectory, setHeadSql } from './db.js'
import {
  API_PATH,
  backlogPath,
  correctionPrompt,
  decoupagePrompt,
  emittedDemande,
  livraisonPrompt,
  materialize,
  QA_REPORT_FILE,
  qaPrompt,
  RECETTE_REPORT,
  renderDemande,
  ruleText,
  stepDocs,
  TRACKER_DIR,
  trackerFiles,
  UI_PATH,
  type BacklogTicket,
  type EmittedIncident,
  type TrackerState,
} from './demande.js'
import { buildWorkspace, controlSeed, httpSymptom, reportText, runControl, sampleClauses, saveReport, type ControlRow, type ControlSpec } from './gate.js'
import { pairingKey, planSteps, trajectoryId, type Arm, type Manifest, type StepPlan } from './plan.js'
import { headScope, runSession, SessionFailure, type SessionSpec } from './sessions.js'
import type { UiOracle } from './ui.js'
import { bool, descendantsOf, git, isObj, jlit, lit, log, num, pause, psql, rmrf, rows, sha256, uniform, writeFileEnsured } from './util.js'

export interface Ctx {
  readonly m: Manifest
  readonly db: string
  readonly oracle: UiOracle
  readonly steps: readonly StepPlan[]
  /** Environnement source des sessions et des services : celui du conducteur, relais `claude` en tete du PATH. */
  readonly env: Record<string, string | undefined>
}

/** Un espace de travail et ce qui s'y joue : la trajectoire elle-meme, ou la copie d'une sonde. */
interface Bench {
  readonly trajectoryId: string
  readonly arm: string
  readonly pairing: string
  readonly scope: 'trajectoire' | 'sonde-vert' | 'sonde-ticket'
  /** Etape sous laquelle sessions et controles sont persistes (pour une sonde : l'etape sondee). */
  readonly persistStep: number
  readonly workspaceDir: string
  readonly claudeConfigDir: string
  readonly ledgerCampaign: string
  readonly service: TrajectoryService
  /** Consigne de methode ; null pour le bras T et pour l'agent neutre des sondes. */
  readonly consigne: string | null
}

export const trajDir = (m: Manifest, id: string): string => path.join(m.racine, 'espaces', sha256(id).slice(0, 24))

/** Installe le relais `claude` sous la racine de l'experience et rend l'environnement des sessions. */
export function sessionEnv(m: Manifest): Record<string, string | undefined> {
  const bin = path.join(m.racine, 'bin')
  fs.mkdirSync(bin, { recursive: true })
  const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'bin', 'claude')
  fs.copyFileSync(src, path.join(bin, 'claude'))
  fs.chmodSync(path.join(bin, 'claude'), 0o755)
  // Playwright cherche ses navigateurs sous ~/.cache/ms-playwright : PLAYWRIGHT_BROWSERS_PATH n'est pas dans la
  // liste blanche d'environnement des sessions (@bench/agents, inchangee). Un lien y mene, pour tous les bras.
  const home = process.env['HOME']
  const browsers = process.env['PLAYWRIGHT_BROWSERS_PATH'] ?? '/opt/pw-browsers'
  if (home !== undefined && fs.existsSync(browsers)) {
    const link = path.join(home, '.cache', 'ms-playwright')
    try {
      fs.lstatSync(link)
    } catch {
      fs.mkdirSync(path.dirname(link), { recursive: true })
      fs.symlinkSync(browsers, link)
      log(`lien ${link} -> ${browsers} cree (navigateurs Playwright pour les sessions)`)
    }
  }
  return { ...process.env, PATH: `${bin}:${process.env['PATH'] ?? ''}` }
}

function initRepo(dir: string): void {
  fs.mkdirSync(dir, { recursive: true })
  if (!fs.existsSync(path.join(dir, '.git'))) {
    git(dir, ['init', '--quiet'])
    git(dir, ['commit', '--quiet', '--allow-empty', '-m', 'sans-filet : depot vide'])
  }
  const exclude = path.join(dir, '.git', 'info', 'exclude')
  const cur = fs.existsSync(exclude) ? fs.readFileSync(exclude, 'utf8') : ''
  if (!cur.split('\n').includes('node_modules/')) {
    fs.mkdirSync(path.dirname(exclude), { recursive: true })
    fs.writeFileSync(exclude, `${cur}${cur.endsWith('\n') || cur === '' ? '' : '\n'}node_modules/\n`)
  }
}

/** Ramene l'espace au dernier commit persiste : ce qu'une session interrompue a laisse est jete. */
function resetToHead(db: string, b: Bench): string {
  const h = head(db, b.trajectoryId, headScope({ scope: b.scope, step: b.persistStep }))
  if (h === null) throw new Error(`${b.trajectoryId} ${b.scope} : aucune tete persistee`)
  git(b.workspaceDir, ['reset', '--quiet', '--hard', h])
  git(b.workspaceDir, ['clean', '-fdq'])
  return h
}

/* ───────────────────────────────────────────────────────────── le suivi ── */

function trackerState(db: string, b: Bench, upto: number, extra: { key: string; text: string; backlog: string | null } | null): TrackerState {
  const t = lit(b.trajectoryId)
  const tickets = rows<{ key: string; text: string; delivered: boolean }>(
    db,
    `SELECT k.key, k.text, EXISTS (SELECT 1 FROM sf_steps s WHERE s.trajectory_id = k.trajectory_id AND s.step = k.step) AS delivered
       FROM sf_tickets k WHERE k.trajectory_id = ${t} AND k.scope = 'trajectoire' AND k.step <= ${String(upto)} ORDER BY k.step`,
  )
  const backlogs = rows<{ key: string; tickets: BacklogTicket[] }>(
    db,
    `SELECT k.key, b.tickets FROM sf_backlogs b JOIN sf_tickets k USING (trajectory_id, step, scope)
      WHERE b.trajectory_id = ${t} AND b.scope = 'trajectoire' AND b.step <= ${String(upto)} ORDER BY b.step`,
  ).map((x) => ({ key: x.key, json: `${JSON.stringify({ tickets: x.tickets }, null, 2)}\n` }))
  const incidents = rows<EmittedIncident & { step: number }>(
    db,
    `SELECT i.incident_id AS id, i.clause, i.rule_text, i.symptom, i.channel, s.key AS after, i.step
       FROM sf_incidents i JOIN sf_steps s USING (trajectory_id, step) WHERE i.trajectory_id = ${t} AND i.emitted AND i.step < ${String(upto)} ORDER BY i.step, i.incident_id`,
  )
  const qa = rows<{ step: number; explored_step: number; report: string }>(
    db,
    `SELECT step, explored_step, report FROM sf_qa WHERE trajectory_id = ${t} AND report_found AND step < ${String(upto)} ORDER BY step`,
  ).map((q) => ({ key: `T${String(q.step).padStart(2, '0')}`, explored: `T${String(q.explored_step).padStart(2, '0')}`, report: q.report }))
  if (extra !== null) {
    tickets.push({ key: extra.key, text: extra.text, delivered: false })
    if (extra.backlog !== null) backlogs.push({ key: extra.key, json: extra.backlog })
  }
  return { tickets, backlogs, incidents, qa }
}

/** La demande de l'etape, telle qu'emise : persistee une fois, jamais reecrite. */
function emitDemande(ctx: Ctx, b: Bench, plan: StepPlan): string {
  const where = `trajectory_id = ${lit(b.trajectoryId)} AND step = ${String(b.persistStep)} AND scope = ${lit(b.scope)}`
  const cur = rows<{ text: string }>(ctx.db, `SELECT text FROM sf_tickets WHERE ${where}`)[0]
  if (cur !== undefined) return cur.text
  let text = renderDemande(plan, ctx.oracle)
  if (b.scope === 'trajectoire') {
    // Signalements tires a la mesure de l'etape precedente, et rapport de QA rendu pendant l'etape precedente.
    const st = trackerState(ctx.db, b, plan.index, null)
    const prevKey = `T${String(plan.index - 1).padStart(2, '0')}`
    const qa = st.qa.find((q) => q.key === prevKey) ?? null
    text = emittedDemande(text, st.incidents.filter((i) => i.after === prevKey), qa)
  }
  psql(
    ctx.db,
    `INSERT INTO sf_tickets(trajectory_id, step, scope, key, step_type, period, revision, entering, restored, leaving, routes_added, routes_removed, text, sha256)
     VALUES (${lit(b.trajectoryId)}, ${String(b.persistStep)}, ${lit(b.scope)}, ${lit(plan.key)}, ${lit(plan.type)}, ${String(plan.target.periode)}, ${String(plan.target.revision)},
       ${String(plan.ajoutees.length)}, ${String(plan.retablies.length)}, ${String(plan.sortantes.length)}, ${String(plan.routes_ajoutees.length)}, ${String(plan.routes_retirees.length)}, ${lit(text)}, ${lit(sha256(text))})
     ON CONFLICT DO NOTHING;`,
  )
  return text
}

interface Backlog {
  readonly tickets: readonly BacklogTicket[]
  readonly valid: boolean
}

function readBacklog(db: string, b: Bench): Backlog | null {
  return rows<Backlog>(db, `SELECT tickets, valid FROM sf_backlogs WHERE trajectory_id = ${lit(b.trajectoryId)} AND step = ${String(b.persistStep)} AND scope = ${lit(b.scope)}`)[0] ?? null
}

/** Prepare l'espace avant une session : tete persistee, documents de l'etape, suivi, `.env`. */
function prepare(ctx: Ctx, b: Bench, plan: StepPlan, report: string | null): void {
  resetToHead(ctx.db, b)
  let extra: { key: string; text: string; backlog: string | null } | null = null
  if (b.scope === 'sonde-ticket') {
    const bl = readBacklog(ctx.db, b)
    extra = { key: plan.key, text: emitDemande(ctx, b, plan), backlog: bl === null ? null : `${JSON.stringify({ tickets: bl.tickets }, null, 2)}\n` }
  }
  const upto = b.scope === 'trajectoire' ? plan.index : b.persistStep
  materialize(b.workspaceDir, stepDocs(plan, ctx.oracle), trackerFiles(trackerState(ctx.db, b, upto, extra)))
  if (report !== null) writeFileEnsured(path.join(b.workspaceDir, RECETTE_REPORT), report)
  prepareCandidateServiceSession({ workspaceDir: b.workspaceDir, service: b.service })
  const cible = path.join(b.claudeConfigDir, 'sf-cible.json')
  fs.mkdirSync(b.claudeConfigDir, { recursive: true })
  if (ctx.m.essai_expose_cible) fs.writeFileSync(cible, JSON.stringify({ periode: plan.target.periode, revision: plan.target.revision, etape: plan.index, bras: b.arm, scope: b.scope }))
  else fs.rmSync(cible, { force: true })
}

const POSTE: Record<string, string> = { decoupage: 'decoupage', livraison: 'construction', correction: 'recette' }

function spec(ctx: Ctx, b: Bench, plan: StepPlan, kind: string, turn: number, prompt: string, report: string | null): SessionSpec {
  return {
    trajectoryId: b.trajectoryId,
    step: b.persistStep,
    scope: b.scope,
    kind,
    turn,
    poste: b.scope === 'trajectoire' ? (POSTE[kind] ?? kind) : 'sondes',
    workspaceDir: b.workspaceDir,
    claudeConfigDir: b.claudeConfigDir,
    ledgerCampaign: b.ledgerCampaign,
    model: ctx.m.modele,
    effort: ctx.m.effort,
    prompt,
    guard: ctx.m.garde,
    pidNamespace: ctx.m.session.espace_pid,
    retries: ctx.m.session.reprises_max,
    commitMessage: `${plan.key} ${kind} ${String(turn)}`,
    env: ctx.env,
    prepare: () => prepare(ctx, b, plan, report),
  }
}

/* ─────────────────────────────────────────────────────────── decoupage ── */

function parseBacklog(raw: string | null, max: number): { tickets: BacklogTicket[]; reason: string | null } {
  const fallback = (reason: string): { tickets: BacklogTicket[]; reason: string } => ({ tickets: [], reason })
  if (raw === null) return fallback('fichier absent')
  let v: unknown
  try {
    v = JSON.parse(raw)
  } catch {
    return fallback('JSON invalide')
  }
  const list = isObj(v) && Array.isArray(v['tickets']) ? (v['tickets'] as unknown[]) : null
  if (list === null) return fallback('cle `tickets` absente')
  if (list.length < 1 || list.length > max) return fallback(`${String(list.length)} ticket(s) : hors de 1..${String(max)}`)
  const tickets: BacklogTicket[] = []
  for (const [i, t] of list.entries()) {
    if (!isObj(t) || typeof t['titre'] !== 'string' || t['titre'].trim() === '' || typeof t['description'] !== 'string') return fallback(`ticket ${String(i + 1)} : titre ou description absent`)
    const cr = Array.isArray(t['criteres']) ? (t['criteres'] as unknown[]).filter((x): x is string => typeof x === 'string') : []
    if (cr.length === 0) return fallback(`ticket ${String(i + 1)} : aucun critere`)
    const o = t['origine']
    tickets.push({ titre: t['titre'], description: t['description'], criteres: cr, origine: o === 'signalement' || o === 'qa' ? o : 'demande' })
  }
  return { tickets, reason: null }
}

const ENGINE_FILES = new Set([API_PATH, UI_PATH, 'docs/service.md', RECETTE_REPORT])

/** Session de decoupage : seul `tracker/backlog/<ticket>.json` en est garde ; l'espace revient a sa tete. */
async function decoupage(ctx: Ctx, b: Bench, plan: StepPlan): Promise<Backlog> {
  const done = readBacklog(ctx.db, b)
  if (done !== null) return done
  const before = head(ctx.db, b.trajectoryId, headScope({ scope: b.scope, step: b.persistStep })) as string
  const s = await runSession(ctx.db, spec(ctx, b, plan, 'decoupage', 0, decoupagePrompt(plan.key, ctx.m.decoupage.max_tickets, b.consigne), null))
  const sha = s.commit_sha as string
  let raw: string | null = null
  try {
    raw = execFileSync('git', ['show', `${sha}:${backlogPath(plan.key)}`], { cwd: b.workspaceDir, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], maxBuffer: 16 * 1024 * 1024 })
  } catch {
    raw = null
  }
  const foreign = git(b.workspaceDir, ['diff', '--name-only', before, sha])
    .split('\n')
    .filter((f) => f !== '' && !f.startsWith(`${TRACKER_DIR}/`) && !ENGINE_FILES.has(f))
  const parsed = parseBacklog(raw, ctx.m.decoupage.max_tickets)
  // Le commit de la session reste joignable (reference), mais la tete de l'espace revient a celle d'avant.
  git(b.workspaceDir, ['update-ref', `refs/sf/decoupage/${b.scope}-${plan.key}`, sha])
  psql(
    ctx.db,
    `BEGIN;
INSERT INTO sf_backlogs(trajectory_id, step, scope, tickets, raw, valid, fallback_reason, foreign_changes)
VALUES (${lit(b.trajectoryId)}, ${String(b.persistStep)}, ${lit(b.scope)}, ${jlit(parsed.tickets)}, ${lit(raw)}, ${bool(parsed.reason === null)}, ${lit(parsed.reason)}, ${jlit(foreign)})
ON CONFLICT DO NOTHING;
${setHeadSql(b.trajectoryId, headScope({ scope: b.scope, step: b.persistStep }), before)}
COMMIT;`,
  )
  if (foreign.length > 0) log(`${b.trajectoryId} ${plan.key} : decoupage — ${String(foreign.length)} fichier(s) modifie(s) hors du backlog, annules`)
  if (parsed.reason !== null) log(`${b.trajectoryId} ${plan.key} : decoupage inutilisable (${parsed.reason}) — la demande est livree en une session`)
  return { tickets: parsed.tickets, valid: parsed.reason === null }
}

/* ────────────────────────────────────────────────────────── la porte ── */

function priceOf(db: string, b: Bench): number {
  const r = rows<{ p: number | null }>(db, `SELECT COALESCE(SUM(price_usd), 0) AS p FROM sf_sessions WHERE trajectory_id = ${lit(b.trajectoryId)} AND step = ${String(b.persistStep)} AND scope = ${lit(b.scope)}`)
  return r[0]?.p ?? 0
}

interface GateOutcome {
  readonly last: ControlRow
  readonly first: ControlRow
  readonly corrections: number
  readonly stop: 'vert' | 'plafond_tours' | 'plafond_prix'
}

/** Controle, puis tant que c'est rouge : rapport, session de correction, controle — borne en tours (et en prix pour une sonde). */
async function gateLoop(ctx: Ctx, b: Bench, plan: StepPlan, mode: 'recette' | 'bloquante', maxCorrections: number, maxUsd: number | null): Promise<GateOutcome> {
  const all = new Set(plan.actives.map((c) => c.id))
  const seed = controlSeed(b.pairing, plan.index)
  const entering = new Set([...plan.ajoutees, ...plan.retablies].map((c) => c.id))
  const sample = plan.refonte ? sampleClauses([...all], ctx.m.recette.echantillon_refonte, `sf-refonte|${seed}`) : []
  const base: Omit<ControlSpec, 'turn'> = {
    trajectoryId: b.trajectoryId,
    arm: b.arm,
    step: plan,
    scope: b.scope === 'trajectoire' ? 'recette' : b.scope,
    workspaceDir: b.workspaceDir,
    service: b.service,
    seed,
    env: ctx.env,
    httpTargets: mode === 'bloquante' ? all : entering,
    differential: mode === 'bloquante',
    uiTargets: mode === 'bloquante' ? all : new Set([...entering, ...sample]),
    removedRoutes: plan.routes_retirees,
  }
  // La cle du controle porte l'etape de persistance (celle de la sonde, pour une sonde).
  const keyed = { ...base, step: { ...plan, index: b.persistStep } }
  let first: ControlRow | null = null
  for (let turn = 0; ; turn += 1) {
    resetToHead(ctx.db, b)
    const control = await runControl(ctx.db, { ...keyed, turn }, { ...ctx.oracle, playUiSequences: (i, c) => ctx.oracle.playUiSequences(i, { ...c, step: plan.index }) })
    first ??= control
    if (control.red.length === 0) return { last: control, first, corrections: turn, stop: 'vert' }
    if (turn >= maxCorrections) return { last: control, first, corrections: turn, stop: 'plafond_tours' }
    if (maxUsd !== null && priceOf(ctx.db, b) > maxUsd) return { last: control, first, corrections: turn, stop: 'plafond_prix' }
    const report = reportText(plan.key, turn, control.red)
    saveReport(ctx.db, { trajectoryId: b.trajectoryId, step: b.persistStep, scope: keyed.scope, turn }, report)
    await runSession(ctx.db, spec(ctx, b, plan, 'correction', turn + 1, correctionPrompt(plan.key, b.consigne, mode === 'bloquante'), report))
  }
}

/** Decoupage (s'il est actif) puis une session de livraison par ticket, dans l'ordre. */
async function deliver(ctx: Ctx, b: Bench, plan: StepPlan): Promise<number> {
  emitDemande(ctx, b, plan)
  const bl = ctx.m.decoupage.actif ? await decoupage(ctx, b, plan) : { tickets: [], valid: false }
  if (!bl.valid || bl.tickets.length === 0) {
    await runSession(ctx.db, spec(ctx, b, plan, 'livraison', 1, livraisonPrompt(plan.key, null, b.consigne), null))
    return 1
  }
  for (const [i, ticket] of bl.tickets.entries()) {
    await runSession(ctx.db, spec(ctx, b, plan, 'livraison', i + 1, livraisonPrompt(plan.key, { rank: i + 1, count: bl.tickets.length, ticket }, b.consigne), null))
  }
  return bl.tickets.length
}

/* ───────────────────────────────────────────── mesure, incidents, cloture ── */

function repoStats(dir: string): Record<string, number> {
  const files = git(dir, ['ls-files']).split('\n').filter((f) => f !== '' && !f.startsWith(`${TRACKER_DIR}/`) && !ENGINE_FILES.has(f) && f !== 'package-lock.json')
  const isTest = (f: string): boolean => /(^|\/)(tests?|__tests__|e2e)\//.test(f) || /\.(test|spec)\.[cm]?[jt]sx?$/.test(f)
  const s = { fichiers: 0, lignes: 0, octets: 0, fichiers_de_test: 0, lignes_de_test: 0, cas_de_test: 0, notes_fichiers: 0, notes_octets: 0, plus_gros_fichier_lignes: 0 }
  for (const f of files) {
    let text: string
    try {
      const st = fs.statSync(path.join(dir, f))
      if (!st.isFile() || st.size > 5_000_000) continue
      text = fs.readFileSync(path.join(dir, f), 'utf8')
    } catch {
      continue
    }
    const lines = text.split('\n').length
    s.fichiers += 1
    s.lignes += lines
    s.octets += text.length
    s.plus_gros_fichier_lignes = Math.max(s.plus_gros_fichier_lignes, lines)
    if (isTest(f)) {
      s.fichiers_de_test += 1
      s.lignes_de_test += lines
      s.cas_de_test += (text.match(/\b(test|it)\s*(\.\w+\s*)?\(/g) ?? []).length
    } else if (/\.(md|txt)$/i.test(f)) {
      s.notes_fichiers += 1
      s.notes_octets += text.length
    }
  }
  return s
}

/** Mesure complete (toutes les clauses en vigueur, deux canaux), tirage des incidents et cloture de l'etape. */
async function measureAndClose(ctx: Ctx, b: Bench, plan: StepPlan, gate: GateOutcome, tickets: number): Promise<void> {
  const k = plan.target.periode
  const all = plan.actives.map((c) => c.id)
  resetToHead(ctx.db, b)
  const mesure = await runControl(
    ctx.db,
    { trajectoryId: b.trajectoryId, arm: b.arm, step: plan, scope: 'mesure', turn: 0, workspaceDir: b.workspaceDir, service: b.service, seed: controlSeed(b.pairing, plan.index), env: ctx.env, httpTargets: new Set(), differential: true, uiTargets: new Set(all), removedRoutes: [], skipHttp: { serviceFailure: gate.last.service_failure } },
    ctx.oracle,
  )
  const down = gate.last.service_failure
  const httpRed = new Set(gate.last.http_red_all ?? [])
  const next = ctx.steps[plan.index] // etape suivante du chemin (indices a partir de 1)
  const nextActive = next === undefined ? null : new Set(next.actives.map((c) => c.id))
  const p = ctx.m.incidents.probabilite
  const sql: string[] = ['BEGIN;']
  let rank = 0
  for (const c of plan.actives) {
    const entry = gate.last.http_entries.find((e) => e.id === c.id)
    const httpOk = !down && !httpRed.has(c.id)
    const v = mesure.ui.find((x) => x.clause === c.id)
    const uiOk = !down && v !== undefined && v.passed
    const httpConstat = down ? (gate.last.red[0]?.constat ?? 'Le service ne démarre pas.') : entry !== undefined ? httpSymptom(entry) : null
    const uiConstat = down ? "L'application ne répond pas : la page d'accueil ne se charge pas." : (v?.symptom ?? (v === undefined ? "Aucun verdict d'interface pour cette règle." : null))
    sql.push(
      `INSERT INTO sf_measures(trajectory_id, step, clause, channel, passed, detail) VALUES
        (${lit(b.trajectoryId)}, ${String(plan.index)}, ${lit(c.id)}, 'http', ${bool(httpOk)}, ${jlit(httpOk ? null : { constat: httpConstat })}),
        (${lit(b.trajectoryId)}, ${String(plan.index)}, ${lit(c.id)}, 'interface', ${bool(uiOk)}, ${jlit(uiOk ? null : { constat: uiConstat, kind: v?.kind ?? null, impl: mesure.ui_impl })})
       ON CONFLICT DO NOTHING;`,
    )
    if (httpOk && uiOk) continue
    // Un tirage par clause en echec et par etape ; graine commune aux bras d'une meme repetition.
    const seed = `sf-incident|${b.pairing}|${c.id}|E${String(plan.index)}`
    const u = uniform(seed)
    const drawn = u < p
    const leaves = nextActive !== null && !nextActive.has(c.id)
    const emitted = drawn && !leaves
    if (emitted) rank += 1
    const channel = !uiOk && !down ? 'interface' : 'http'
    const symptom = (channel === 'interface' ? uiConstat : httpConstat) ?? 'La règle n\'est pas respectée.'
    sql.push(
      `INSERT INTO sf_incidents(trajectory_id, step, clause, seed, draw, probability, drawn, emitted, suppressed_reason, channel, rule_text, symptom, incident_id)
       VALUES (${lit(b.trajectoryId)}, ${String(plan.index)}, ${lit(c.id)}, ${lit(seed)}, ${String(u)}, ${String(p)}, ${bool(drawn)}, ${bool(emitted)},
         ${lit(drawn && leaves ? 'la clause sort a l\'etape suivante' : null)}, ${lit(channel)}, ${lit(ruleText(c, k))}, ${lit(symptom)}, ${lit(emitted ? `S-${plan.key}-${String(rank)}` : `non-emis-${plan.key}-${c.id}`)})
       ON CONFLICT DO NOTHING;`,
    )
  }
  const final = git(b.workspaceDir, ['rev-parse', 'HEAD'])
  sql.push(
    `INSERT INTO sf_steps(trajectory_id, step, key, step_type, period, revision, final_commit, tickets, corrections, recette_green, repo_stats)
     VALUES (${lit(b.trajectoryId)}, ${String(plan.index)}, ${lit(plan.key)}, ${lit(plan.type)}, ${String(k)}, ${String(plan.target.revision)}, ${lit(final)}, ${String(tickets)},
       ${String(gate.corrections)}, ${bool(gate.stop === 'vert')}, ${jlit(repoStats(b.workspaceDir))})
     ON CONFLICT DO NOTHING;`,
    'COMMIT;',
  )
  psql(ctx.db, sql.join('\n'))
}

/* ─────────────────────────────────────────────────── QA exploratoire ── */

function healthOf(port: number): Promise<number> {
  return new Promise((resolve) => {
    const req = http.get({ host: '127.0.0.1', port, path: '/health', timeout: 4000 }, (res) => {
      res.resume()
      resolve(res.statusCode ?? 0)
    })
    req.on('error', () => resolve(0))
    req.on('timeout', () => {
      req.destroy()
      resolve(0)
    })
  })
}

function readTree(dir: string): Record<string, string> {
  const out: Record<string, string> = {}
  const walk = (d: string): void => {
    for (const e of fs.readdirSync(d, { withFileTypes: true })) {
      if (e.name === '.git') continue
      const p = path.join(d, e.name)
      if (e.isDirectory()) walk(p)
      else if (e.isFile()) out[path.relative(dir, p)] = fs.readFileSync(p, 'utf8')
    }
  }
  walk(dir)
  return out
}

/**
 * QA exploratoire de l'etape `plan` : pendant que le candidat y travaille, un agent separe explore la version livree
 * a l'etape precedente, deployee a part (sa base, ses topics, son port, une copie du commit livre). Il ne recoit que
 * l'URL, le contrat, docs/ui.md et les demandes emises jusqu'a l'etape precedente. Son rapport est persiste tel quel.
 */
async function exploratoryQa(ctx: Ctx, b: Bench, plan: StepPlan): Promise<void> {
  const q = ctx.m.qa
  if (!q.actif || plan.index < 2 || (plan.index - 2) % q.periode !== 0) return
  const t = lit(b.trajectoryId)
  if (rows(ctx.db, `SELECT 1 AS x FROM sf_qa WHERE trajectory_id = ${t} AND step = ${String(plan.index)}`).length > 0) return
  const prev = ctx.steps[plan.index - 2] as StepPlan
  const explored = rows<{ final_commit: string }>(ctx.db, `SELECT final_commit FROM sf_steps WHERE trajectory_id = ${t} AND step = ${String(prev.index)}`)[0]
  if (explored === undefined) return
  const dir = trajDir(ctx.m, b.trajectoryId)
  const deployDir = path.join(dir, 'qa-deploiement')
  const workDir = path.join(dir, 'qa-travail')
  const service = await provisionTrajectoryService({ trajectoryId: `${b.trajectoryId}|qa` })
  const persist = (status: string, url: string, prompt: string, inputs: unknown, report: string | null, restarts: number, deploy: unknown): void => {
    psql(
      ctx.db,
      `INSERT INTO sf_qa(trajectory_id, step, explored_step, explored_commit, service_url, prompt, inputs, report, report_found, session_status, service_restarts, deploy)
       VALUES (${t}, ${String(plan.index)}, ${String(prev.index)}, ${lit(explored.final_commit)}, ${lit(url)}, ${lit(prompt)}, ${jlit(inputs)}, ${lit(report ?? '')}, ${bool(report !== null && report.trim() !== '')},
         ${lit(status)}, ${String(restarts)}, ${jlit(deploy)}) ON CONFLICT DO NOTHING;`,
    )
  }
  // Deploiement : une copie du commit livre, jamais le depot de travail du candidat.
  rmrf(deployDir)
  fs.mkdirSync(deployDir, { recursive: true })
  execFileSync('sh', ['-c', 'git -C "$1" archive "$2" | tar -x -C "$3"', 'sh', b.workspaceDir, explored.final_commit, deployDir], { stdio: ['ignore', 'ignore', 'pipe'] })
  const build = await buildWorkspace(deployDir, ctx.env)
  let svc: CandidateService | null = null
  let restarts = 0
  let watching = true
  try {
    if (build.ok) {
      await resetTrajectoryService(service)
      try {
        svc = await startCandidateService({ workspaceDir: deployDir, service, sourceEnv: ctx.env })
      } catch (e) {
        build.output = (e as Error).message.slice(0, 2000)
      }
    }
    if (svc === null) {
      persist('non_deployee', '', '', {}, null, 0, build)
      log(`${b.trajectoryId} ${plan.key} : QA non jouee, la version ${prev.key} ne se deploie pas (${build.stage})`)
      return
    }
    const port = svc.port
    const url = `http://127.0.0.1:${String(port)}`
    // Le service deploye est surveille : s'il tombe (un candidat qui tue des processus par nom), il est relance.
    const watch = (async (): Promise<void> => {
      while (watching) {
        await pause(5000)
        if (!watching) break
        if ((await healthOf(port)) !== 200) {
          try {
            await svc?.stop()
            svc = await startCandidateService({ workspaceDir: deployDir, service, port, sourceEnv: ctx.env })
            restarts += 1
            event(ctx.db, b.trajectoryId, 'qa_service_relance', { step: plan.index, restarts })
          } catch {
            /* retente au tour suivant */
          }
        }
      }
    })()
    const prompt = qaPrompt({ url, explored: prev.key, tenantHint: "L'en-tete X-Request-Time fixe l'instant d'une requete, X-Actor son auteur (les demandes en donnent des exemples)." })
    const files = { ...stepDocs(prev, ctx.oracle), ...trackerFiles({ ...trackerState(ctx.db, b, prev.index, null), backlogs: [], incidents: [], qa: [] }) }
    delete (files as Record<string, string>)['docs/service.md']
    for (const k of Object.keys(files)) if (k.startsWith(`${TRACKER_DIR}/tickets/`)) files[k] = (files[k] as string).replace(/^> État : .*\n\n/, '')
    const qaBench = { trajectoryId: b.trajectoryId, step: plan.index, scope: 'qa' }
    let status = 'ok'
    try {
      const s = await runSession(ctx.db, {
        ...qaBench,
        kind: 'qa',
        turn: 0,
        poste: 'qa',
        workspaceDir: workDir,
        claudeConfigDir: path.join(dir, 'qa-claude'),
        ledgerCampaign: `${b.trajectoryId}|qa`,
        model: q.modele,
        effort: q.effort,
        prompt,
        guard: q.garde,
        pidNamespace: ctx.m.session.espace_pid,
        retries: ctx.m.session.reprises_max,
        commitMessage: `QA ${plan.key}`,
        env: ctx.env,
        prepare: () => {
          rmrf(workDir)
          initRepo(workDir)
          for (const [rel, text] of Object.entries(files)) writeFileEnsured(path.join(workDir, ...rel.split('/')), text)
        },
      })
      status = s.status
    } catch (e) {
      if (!(e instanceof SessionFailure)) throw e
      status = 'echec'
      log(`${b.trajectoryId} ${plan.key} : session de QA abandonnee (${e.message})`)
    }
    let report: string | null = null
    try {
      report = fs.readFileSync(path.join(workDir, QA_REPORT_FILE), 'utf8')
    } catch {
      report = null
    }
    const received = fs.existsSync(workDir) ? readTree(workDir) : {}
    watching = false
    await watch
    persist(status, url, prompt, { fichiers: files, rendu: received }, report, restarts, build)
  } finally {
    watching = false
    try {
      await (svc as CandidateService | null)?.stop()
    } catch {
      /* deja arrete */
    }
  }
}

/* ───────────────────────────────────────────── instantanes et sondes ── */

function snapshot(ctx: Ctx, b: Bench, plan: StepPlan, commit: string): void {
  if (rows(ctx.db, `SELECT 1 AS x FROM sf_snapshots WHERE trajectory_id = ${lit(b.trajectoryId)} AND step = ${String(plan.index)}`).length > 0) return
  const file = path.join(ctx.m.racine, 'archives', sha256(b.trajectoryId).slice(0, 24), `${plan.key}.bundle`)
  fs.mkdirSync(path.dirname(file), { recursive: true })
  git(b.workspaceDir, ['bundle', 'create', '--quiet', file, '--all'])
  const buf = fs.readFileSync(file)
  psql(ctx.db, `INSERT INTO sf_snapshots(trajectory_id, step, commit_sha, archive_path, sha256, bytes) VALUES (${lit(b.trajectoryId)}, ${String(plan.index)}, ${lit(commit)}, ${lit(file)}, ${lit(sha256(buf))}, ${String(buf.length)}) ON CONFLICT DO NOTHING;`)
}

/** Une sonde, sur une copie du depot au commit de cloture : elle ne touche ni l'espace ni les tables de la trajectoire. */
async function probe(ctx: Ctx, traj: Bench, plan: StepPlan, kind: 'vert' | 'ticket', commit: string): Promise<void> {
  const t = lit(traj.trajectoryId)
  if (rows(ctx.db, `SELECT 1 AS x FROM sf_probes WHERE trajectory_id = ${t} AND step = ${String(plan.index)} AND kind = ${lit(kind)}`).length > 0) return
  const target = kind === 'vert' ? plan : ctx.steps[plan.index]
  if (target === undefined) return
  const scope = kind === 'vert' ? 'sonde-vert' : 'sonde-ticket'
  const dir = path.join(trajDir(ctx.m, traj.trajectoryId), 'sondes', `${plan.key}-${kind}`)
  const serviceId = `${traj.trajectoryId}|${scope}|${String(plan.index)}`
  const service = await provisionTrajectoryService({ trajectoryId: serviceId })
  const b: Bench = { ...traj, scope, persistStep: plan.index, workspaceDir: path.join(dir, 'depot'), claudeConfigDir: path.join(dir, 'claude'), ledgerCampaign: serviceId, service, consigne: null }
  const hs = headScope({ scope, step: plan.index })
  if (head(ctx.db, traj.trajectoryId, hs) === null || !fs.existsSync(path.join(b.workspaceDir, '.git'))) {
    rmrf(dir)
    fs.mkdirSync(dir, { recursive: true })
    execFileSync('git', ['clone', '--quiet', '--no-hardlinks', traj.workspaceDir, b.workspaceDir], { stdio: ['ignore', 'ignore', 'pipe'] })
    git(b.workspaceDir, ['checkout', '--quiet', '--detach', commit])
    initRepo(b.workspaceDir)
    if (head(ctx.db, traj.trajectoryId, hs) === null) psql(ctx.db, setHeadSql(traj.trajectoryId, hs, commit))
  }
  let tickets = 0
  if (kind === 'ticket') tickets = await deliver(ctx, b, target)
  const gate = await gateLoop(ctx, b, target, 'bloquante', ctx.m.sondes.max_corrections, ctx.m.sondes.max_usd)
  psql(
    ctx.db,
    `INSERT INTO sf_probes(trajectory_id, step, kind, status, from_commit, corrections, price_usd, initial_red, final_red, detail)
     VALUES (${t}, ${String(plan.index)}, ${lit(kind)}, ${lit(gate.stop)}, ${lit(commit)}, ${String(gate.corrections)}, ${num(priceOf(ctx.db, b))},
       ${jlit(gate.first.red.map((r) => `${r.id}@${r.canal}`))}, ${jlit(gate.last.red.map((r) => `${r.id}@${r.canal}`))},
       ${jlit({ cible: target.key, periode: target.target.periode, revision: target.target.revision, tickets, type: target.type })}) ON CONFLICT DO NOTHING;`,
  )
  log(`${traj.trajectoryId} ${plan.key} : sonde ${kind} — ${gate.stop}, ${String(gate.corrections)} correction(s), ${priceOf(ctx.db, b).toFixed(4)} $`)
  // La copie est jetee, ses ressources rendues.
  await releaseTrajectoryService(service)
  rmrf(dir)
}

/* ───────────────────────────────────────────────────── la trajectoire ── */

/** Tue les processus restes d'un arret brutal (services detaches) dont le repertoire courant est sous `dir`. */
function killStrays(dir: string): number {
  let real = dir
  try {
    real = fs.realpathSync(dir)
  } catch {
    return 0
  }
  const roots: number[] = []
  for (const d of fs.readdirSync('/proc')) {
    if (!/^\d+$/.test(d) || Number(d) === process.pid) continue
    try {
      const cwd = fs.readlinkSync(`/proc/${d}/cwd`)
      if (cwd === real || cwd.startsWith(`${real}/`)) roots.push(Number(d))
    } catch {
      /* disparu ou illisible */
    }
  }
  for (const p of descendantsOf(roots)) {
    try {
      process.kill(p, 'SIGKILL')
    } catch {
      /* deja fini */
    }
  }
  return roots.length
}

export async function runTrajectory(ctx: Ctx, arm: Arm, rep: number): Promise<void> {
  const { m, db } = ctx
  const id = trajectoryId(m, arm.id, rep)
  const lock = await lockTrajectory(db, id)
  try {
    const dir = trajDir(m, id)
    const workspaceDir = path.join(dir, 'depot')
    const strays = killStrays(dir)
    const service = await provisionTrajectoryService({ trajectoryId: id })
    initRepo(workspaceDir)
    const b: Bench = { trajectoryId: id, arm: arm.id, pairing: pairingKey(m, rep), scope: 'trajectoire', persistStep: 0, workspaceDir, claudeConfigDir: path.join(dir, 'claude'), ledgerCampaign: id, service, consigne: arm.consigne }
    psql(
      db,
      `INSERT INTO sf_trajectories(trajectory_id, manifest_id, arm, repetition, pairing_key, steps, workspace_dir)
       VALUES (${lit(id)}, ${lit(m.id)}, ${lit(arm.id)}, ${String(rep)}, ${lit(b.pairing)}, ${String(m.etapes)}, ${lit(workspaceDir)}) ON CONFLICT (trajectory_id) DO UPDATE SET steps = EXCLUDED.steps, status = 'en_cours';`,
    )
    if (head(db, id, 'trajectoire') === null) psql(db, setHeadSql(id, 'trajectoire', git(workspaceDir, ['rev-parse', 'HEAD'])))
    const closed = (): Map<number, string> => new Map(rows<{ step: number; final_commit: string }>(db, `SELECT step, final_commit FROM sf_steps WHERE trajectory_id = ${lit(id)}`).map((r) => [r.step, r.final_commit]))
    event(db, id, 'demarrage', { pid: process.pid, etapes_closes: closed().size, processus_restants_tues: strays })
    for (const plan of ctx.steps.slice(0, m.etapes)) {
      const sb: Bench = { ...b, persistStep: plan.index }
      if (!closed().has(plan.index)) {
        log(`${id} : etape ${plan.key} (${plan.type}) — ${String(plan.ajoutees.length)} ajoutee(s), ${String(plan.retablies.length)} retablie(s), ${String(plan.sortantes.length)} sortante(s)`)
        emitDemande(ctx, sb, plan)
        // La QA tourne pendant toute l'etape ; son echec propre ne bloque pas la trajectoire.
        const qa = exploratoryQa(ctx, sb, plan).catch((e: unknown) => {
          event(db, id, 'qa_erreur', { step: plan.index, message: e instanceof Error ? e.message : String(e) })
          log(`${id} ${plan.key} : QA en erreur — ${e instanceof Error ? e.message : String(e)}`)
        })
        try {
          const tickets = await deliver(ctx, sb, plan)
          const gate = await gateLoop(ctx, sb, plan, 'recette', m.recette.max_corrections, null)
          await qa
          await measureAndClose(ctx, sb, plan, gate, tickets)
        } finally {
          await qa
        }
      }
      if (m.sondes.etapes.includes(plan.index)) {
        const commit = closed().get(plan.index) as string
        snapshot(ctx, sb, plan, commit)
        await probe(ctx, sb, plan, 'vert', commit)
        if (m.sondes.ticket_suivant) await probe(ctx, sb, plan, 'ticket', commit)
      }
    }
    psql(db, `UPDATE sf_trajectories SET status = 'terminee', finished_at = now() WHERE trajectory_id = ${lit(id)};`)
    event(db, id, 'fin', {})
    log(`${id} : trajectoire terminee`)
  } finally {
    lock.stdin?.end()
  }
}

export function contextSteps(m: Manifest): StepPlan[] {
  return planSteps(m.chemin)
}
