// The loop of one trajectory. For each step of the path: request, exploratory QA in parallel, split, one delivery
// session per ticket, acceptance (at most 3 fix turns), full measure (never passed on), incident draw, closing, then
// snapshot and debt probes. Every sub-step is persisted before the next one and is never replayed: re-running the
// same command resumes where the stop happened.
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
import { OVERLAY } from './english.js'
import { buildWorkspace, controlSeed, reportText, runControl, saveReport, type ControlRow, type ControlSpec } from './gate.js'
import { Measurer, scheduleMeasureSql } from './measure.js'
import { pairingKey, planSteps, stepKey, trajectoryId, type Arm, type Manifest, type Role, type StepPlan } from './plan.js'
import {
  ACCEPTANCE_REPORT,
  API_PATH,
  backlogPath,
  deliveryPrompt,
  emittedRequest,
  fixPrompt,
  groupIncidents,
  materialize,
  QA_REPORT_FILE,
  qaPrompt,
  renderRequest,
  SERVICE_PATH,
  splitPrompt,
  stepDocs,
  TRACKER_DIR,
  trackerFiles,
  UI_PATH,
  type BacklogTicket,
  type EmittedIncident,
  type TrackerState,
} from './request.js'
import { PoDesk, questionThreads } from './po.js'
import { headScope, runSession, SessionFailure, type SessionSpec } from './sessions.js'
import type { UiOracle } from './ui.js'
import { bool, descendantsOf, git, isObj, jlit, lit, log, num, pause, psql, rmrf, rows, sha256, uniform, writeFileEnsured } from './util.js'

export interface Ctx {
  readonly m: Manifest
  readonly db: string
  readonly oracle: UiOracle
  readonly steps: readonly StepPlan[]
  /** Source environment of sessions and services: the conductor's, with the `claude` relay first in PATH. */
  readonly env: Record<string, string | undefined>
  /** Product owner desk of this process (`ask-po`). */
  readonly po: PoDesk
}

type Scope = 'trajectory' | 'probe-green' | 'probe-next'

/** A workspace and what is played in it: the trajectory itself, or the copy used by a probe. */
interface Bench {
  readonly trajectoryId: string
  readonly arm: string
  readonly pairing: string
  readonly scope: Scope
  /** Step under which sessions and controls are persisted (for a probe: the probed step). */
  readonly persistStep: number
  readonly workspaceDir: string
  readonly claudeConfigDir: string
  readonly ledgerCampaign: string
  readonly service: TrajectoryService
  /** Method instruction; null for arm T and for the neutral agent of the probes. */
  readonly instruction: string | null
  /** Model and effort of delivery and fix sessions: the arm's (candidate), or the probe agent's. */
  readonly role: Role
  /** Skills installed for the sessions played in this workspace (the arm's; none for a probe). */
  readonly skillsDir: string | null
}

export const trajDir = (m: Manifest, id: string): string => path.join(m.root, 'workspaces', sha256(id).slice(0, 24))

/** Installs the `claude` relay under the experiment root and returns the environment of the sessions. */
export function sessionEnv(m: Manifest): Record<string, string | undefined> {
  const bin = path.join(m.root, 'bin')
  fs.mkdirSync(bin, { recursive: true })
  const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'bin', 'claude')
  for (const f of ['claude', 'ask-po']) {
    fs.copyFileSync(path.join(path.dirname(src), f), path.join(bin, f))
    fs.chmodSync(path.join(bin, f), 0o755)
  }
  // Playwright looks for its browsers under ~/.cache/ms-playwright: PLAYWRIGHT_BROWSERS_PATH is not in the session
  // environment allowlist (@bench/agents, unchanged). A symlink leads there, for every arm alike.
  const home = process.env['HOME']
  const browsers = process.env['PLAYWRIGHT_BROWSERS_PATH'] ?? '/opt/pw-browsers'
  if (home !== undefined && fs.existsSync(browsers)) {
    const link = path.join(home, '.cache', 'ms-playwright')
    try {
      fs.lstatSync(link)
    } catch {
      fs.mkdirSync(path.dirname(link), { recursive: true })
      fs.symlinkSync(browsers, link)
      log(`symlink ${link} -> ${browsers} created (Playwright browsers for the sessions)`)
    }
  }
  return { ...process.env, PATH: `${bin}:${process.env['PATH'] ?? ''}` }
}

function initRepo(dir: string): void {
  fs.mkdirSync(dir, { recursive: true })
  if (!fs.existsSync(path.join(dir, '.git'))) {
    git(dir, ['init', '--quiet'])
    git(dir, ['commit', '--quiet', '--allow-empty', '-m', 'no-net: empty repository'])
  }
  const exclude = path.join(dir, '.git', 'info', 'exclude')
  const cur = fs.existsSync(exclude) ? fs.readFileSync(exclude, 'utf8') : ''
  if (!cur.split('\n').includes('node_modules/')) {
    fs.mkdirSync(path.dirname(exclude), { recursive: true })
    fs.writeFileSync(exclude, `${cur}${cur.endsWith('\n') || cur === '' ? '' : '\n'}node_modules/\n`)
  }
}

const headOf = (b: Bench): string => headScope({ scope: b.scope, step: b.persistStep })

/** Brings the workspace back to the last persisted commit: whatever an interrupted session left is discarded. */
function resetToHead(db: string, b: Bench): string {
  const h = head(db, b.trajectoryId, headOf(b))
  if (h === null) throw new Error(`${b.trajectoryId} ${b.scope}: no persisted head`)
  git(b.workspaceDir, ['reset', '--quiet', '--hard', h])
  git(b.workspaceDir, ['clean', '-fdq'])
  return h
}

/* ───────────────────────────────────────────────────────────── tracker ── */

function trackerState(db: string, b: Bench, upto: number, extra: { key: string; text: string; backlog: string | null } | null): TrackerState {
  const t = lit(b.trajectoryId)
  const tickets = rows<{ key: string; text: string; delivered: boolean }>(
    db,
    `SELECT k.key, k.text, EXISTS (SELECT 1 FROM sf_steps s WHERE s.trajectory_id = k.trajectory_id AND s.step = k.step) AS delivered
       FROM sf_tickets k WHERE k.trajectory_id = ${t} AND k.scope = 'trajectory' AND k.step <= ${String(upto)} ORDER BY k.step`,
  )
  const backlogs = rows<{ key: string; tickets: BacklogTicket[] }>(
    db,
    `SELECT k.key, b.tickets FROM sf_backlogs b JOIN sf_tickets k USING (trajectory_id, step, scope)
      WHERE b.trajectory_id = ${t} AND b.scope = 'trajectory' AND b.valid AND b.step <= ${String(upto)} ORDER BY b.step`,
  ).map((x) => ({ key: x.key, json: `${JSON.stringify({ tickets: x.tickets }, null, 2)}\n` }))
  const incidents = rows<EmittedIncident & { emitted_step: number }>(
    db,
    `SELECT i.incident_id AS id, i.clause, i.rule_text, i.symptom, i.channel, i.kind, s.key AS after, i.emitted_step
       FROM sf_incidents i JOIN sf_steps s USING (trajectory_id, step) WHERE i.trajectory_id = ${t} AND i.emitted AND i.emitted_step <= ${String(upto)} ORDER BY i.step, i.incident_id`,
  )
  const qa = rows<{ step: number; explored_step: number; report: string }>(
    db,
    `SELECT step, explored_step, report FROM sf_qa WHERE trajectory_id = ${t} AND report_found AND step < ${String(upto)} ORDER BY step`,
  ).map((q) => ({ key: stepKey(q.step), explored: stepKey(q.explored_step), report: q.report }))
  if (extra !== null) {
    tickets.push({ key: extra.key, text: extra.text, delivered: false })
    if (extra.backlog !== null) backlogs.push({ key: extra.key, json: extra.backlog })
  }
  return { tickets, backlogs, incidents, qa, questions: questionThreads(db, b.trajectoryId, upto, b.scope === 'trajectory' ? null : b.scope) }
}

/** The request of the step, as emitted: persisted once, never rewritten. */
function emitRequest(ctx: Ctx, b: Bench, plan: StepPlan): string {
  const where = `trajectory_id = ${lit(b.trajectoryId)} AND step = ${String(b.persistStep)} AND scope = ${lit(b.scope)}`
  const cur = rows<{ text: string }>(ctx.db, `SELECT text FROM sf_tickets WHERE ${where}`)[0]
  if (cur !== undefined) return cur.text
  let text = renderRequest(plan, ctx.oracle, { clarifications: ctx.m.request.include_clarifications })
  let claim = ''
  if (b.scope === 'trajectory') {
    // Incidents: every drawn incident whose measure is available and that no request carries yet is attached to
    // THIS request (the first one emitted after its measure completed) — unless its clause is no longer in force
    // at this step. The QA report is the one written during the previous step.
    const t = lit(b.trajectoryId)
    const active = new Set(plan.active.map((c) => c.id))
    const ready = rows<EmittedIncident & { step: number }>(
      ctx.db,
      `SELECT i.incident_id AS id, i.clause, i.rule_text, i.symptom, i.channel, i.kind, s.key AS after, i.step
         FROM sf_incidents i JOIN sf_steps s USING (trajectory_id, step)
        WHERE i.trajectory_id = ${t} AND i.drawn AND i.emitted_step IS NULL AND i.suppressed_reason IS NULL AND i.step < ${String(plan.index)} ORDER BY i.step, i.incident_id`,
    )
    const inForce = (id: string): boolean => active.has(id) || id.startsWith('ui:')
    const carried = ready.filter((i) => inForce(i.clause))
    const gone = ready.filter((i) => !inForce(i.clause))
    const key = (i: { step: number; clause: string }): string => `(step = ${String(i.step)} AND clause = ${lit(i.clause)})`
    if (carried.length > 0) claim += `UPDATE sf_incidents SET emitted = true, emitted_step = ${String(plan.index)} WHERE trajectory_id = ${t} AND (${carried.map(key).join(' OR ')});\n`
    if (gone.length > 0) claim += `UPDATE sf_incidents SET suppressed_reason = 'clause no longer in force when its measure became available (step ${String(plan.index)})' WHERE trajectory_id = ${t} AND (${gone.map(key).join(' OR ')});\n`
    const prevKey = stepKey(plan.index - 1)
    const qa = trackerState(ctx.db, b, plan.index, null).qa.find((q) => q.key === prevKey) ?? null
    text = emittedRequest(text, groupIncidents(carried), qa)
  }
  psql(
    ctx.db,
    `BEGIN;
INSERT INTO sf_tickets(trajectory_id, step, scope, key, step_type, period, revision, entering, restored, leaving, routes_added, routes_removed, text, sha256, text_overlay)
     VALUES (${lit(b.trajectoryId)}, ${String(b.persistStep)}, ${lit(b.scope)}, ${lit(plan.key)}, ${lit(plan.type)}, ${String(plan.target.period)}, ${String(plan.target.revision)},
       ${String(plan.added.length)}, ${String(plan.restored.length)}, ${String(plan.leaving.length)}, ${String(plan.routes_added.length)}, ${String(plan.routes_removed.length)}, ${lit(text)}, ${lit(sha256(text))}, ${lit(OVERLAY)});
${claim}COMMIT;`,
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

/** Prepares the workspace before a session: persisted head, documents of the step, tracker, `.env`. */
function prepare(ctx: Ctx, b: Bench, plan: StepPlan, report: string | null, kind: string, turn: number): void {
  resetToHead(ctx.db, b)
  // First: questions asked by an earlier, non-persisted attempt of this session are discarded, so that the tracker
  // written below does not show the replayed session its own earlier answers.
  const docs = stepDocs(plan, ctx.oracle)
  ctx.po.register(b.claudeConfigDir, {
    trajectoryId: b.trajectoryId,
    step: b.persistStep,
    scope: b.scope,
    kind,
    turn,
    plan,
    request: emitRequest(ctx, b, plan),
    contract: docs[API_PATH] ?? '',
    uiDoc: docs[UI_PATH] ?? '',
    dir: path.dirname(b.claudeConfigDir),
    ledgerCampaign: `${b.ledgerCampaign}|po`,
    env: ctx.env,
  })
  let extra: { key: string; text: string; backlog: string | null } | null = null
  if (b.scope === 'probe-next') {
    const bl = readBacklog(ctx.db, b)
    extra = { key: plan.key, text: emitRequest(ctx, b, plan), backlog: bl === null || !bl.valid ? null : `${JSON.stringify({ tickets: bl.tickets }, null, 2)}\n` }
  }
  const upto = b.scope === 'trajectory' ? plan.index : b.persistStep
  materialize(b.workspaceDir, docs, trackerFiles(trackerState(ctx.db, b, upto, extra)))
  if (report !== null) writeFileEnsured(path.join(b.workspaceDir, ACCEPTANCE_REPORT), report)
  prepareCandidateServiceSession({ workspaceDir: b.workspaceDir, service: b.service })
  const target = path.join(b.claudeConfigDir, 'sf-target.json')
  fs.mkdirSync(b.claudeConfigDir, { recursive: true })
  if (ctx.m.dry_run_expose_target) fs.writeFileSync(target, JSON.stringify({ period: plan.target.period, revision: plan.target.revision, step: plan.index, arm: b.arm, scope: b.scope }))
  else fs.rmSync(target, { force: true })
}

const askPo = (ctx: Ctx): number | null => (ctx.m.po.enabled ? ctx.m.po.max_questions_per_session : null)

const COST_ITEM: Record<string, string> = { split: 'split', delivery: 'build', fix: 'acceptance' }

function spec(ctx: Ctx, b: Bench, plan: StepPlan, kind: string, turn: number, prompt: string, report: string | null): SessionSpec {
  return {
    trajectoryId: b.trajectoryId,
    step: b.persistStep,
    scope: b.scope,
    kind,
    turn,
    costItem: b.scope === 'trajectory' ? (COST_ITEM[kind] ?? kind) : 'probes',
    workspaceDir: b.workspaceDir,
    claudeConfigDir: b.claudeConfigDir,
    ledgerCampaign: b.ledgerCampaign,
    // Split sessions of the trajectory run with the split role; every session of a probe with the probe role.
    model: (b.scope === 'trajectory' && kind === 'split' ? ctx.m.split : b.role).model,
    effort: (b.scope === 'trajectory' && kind === 'split' ? ctx.m.split : b.role).effort,
    prompt,
    guard: ctx.m.guard,
    pidNamespace: ctx.m.session.pid_namespace,
    retries: ctx.m.session.max_retries,
    commitMessage: `${plan.key} ${kind} ${String(turn)}`,
    env: ctx.env,
    prepare: () => prepare(ctx, b, plan, report, kind, turn),
    skillsDir: b.skillsDir,
    extraTools: b.skillsDir === null ? [] : ['Skill'],
  }
}

/* ─────────────────────────────────────────────────────────────── split ── */

function parseBacklog(raw: string | null, max: number): { tickets: BacklogTicket[]; reason: string | null } {
  const fallback = (reason: string): { tickets: BacklogTicket[]; reason: string } => ({ tickets: [], reason })
  if (raw === null) return fallback('file missing')
  let v: unknown
  try {
    v = JSON.parse(raw)
  } catch {
    return fallback('invalid JSON')
  }
  const list = isObj(v) && Array.isArray(v['tickets']) ? (v['tickets'] as unknown[]) : null
  if (list === null) return fallback('`tickets` key missing')
  if (list.length < 1 || list.length > max) return fallback(`${String(list.length)} ticket(s): outside 1..${String(max)}`)
  const tickets: BacklogTicket[] = []
  for (const [i, t] of list.entries()) {
    if (!isObj(t) || typeof t['title'] !== 'string' || t['title'].trim() === '' || typeof t['description'] !== 'string') return fallback(`ticket ${String(i + 1)}: title or description missing`)
    const cr = Array.isArray(t['criteria']) ? (t['criteria'] as unknown[]).filter((x): x is string => typeof x === 'string') : []
    if (cr.length === 0) return fallback(`ticket ${String(i + 1)}: no acceptance criterion`)
    const o = t['origin']
    tickets.push({ title: t['title'], description: t['description'], criteria: cr, origin: o === 'incident' || o === 'qa' ? o : 'request' })
  }
  return { tickets, reason: null }
}

const ENGINE_FILES = new Set([API_PATH, UI_PATH, SERVICE_PATH, ACCEPTANCE_REPORT])

/** Splitting session: only `tracker/backlog/<ticket>.json` is kept from it; the workspace goes back to its head. */
async function split(ctx: Ctx, b: Bench, plan: StepPlan): Promise<Backlog> {
  const done = readBacklog(ctx.db, b)
  if (done !== null) return done
  const before = head(ctx.db, b.trajectoryId, headOf(b)) as string
  const s = await runSession(ctx.db, spec(ctx, b, plan, 'split', 0, splitPrompt(plan.key, ctx.m.split.max_tickets, b.instruction, askPo(ctx)), null))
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
  const parsed = parseBacklog(raw, ctx.m.split.max_tickets)
  // The session's commit stays reachable (a ref), but the head of the workspace goes back to what it was.
  git(b.workspaceDir, ['update-ref', `refs/sf/split/${b.scope}-${plan.key}`, sha])
  psql(
    ctx.db,
    `BEGIN;
INSERT INTO sf_backlogs(trajectory_id, step, scope, tickets, raw, valid, fallback_reason, foreign_changes)
VALUES (${lit(b.trajectoryId)}, ${String(b.persistStep)}, ${lit(b.scope)}, ${jlit(parsed.tickets)}, ${lit(raw)}, ${bool(parsed.reason === null)}, ${lit(parsed.reason)}, ${jlit(foreign)})
ON CONFLICT DO NOTHING;
${setHeadSql(b.trajectoryId, headOf(b), before)}
COMMIT;`,
  )
  if (foreign.length > 0) log(`${b.trajectoryId} ${plan.key}: split — ${String(foreign.length)} file(s) changed outside the backlog, undone`)
  if (parsed.reason !== null) log(`${b.trajectoryId} ${plan.key}: split unusable (${parsed.reason}) — the request is delivered in one session`)
  return { tickets: parsed.tickets, valid: parsed.reason === null }
}

/* ──────────────────────────────────────────────────────────── the gate ── */

function priceOf(db: string, b: Bench): number {
  const r = rows<{ p: number | null }>(db, `SELECT COALESCE(SUM(price_usd), 0) AS p FROM sf_sessions WHERE trajectory_id = ${lit(b.trajectoryId)} AND step = ${String(b.persistStep)} AND scope = ${lit(b.scope)}`)
  return r[0]?.p ?? 0
}

interface GateOutcome {
  readonly last: ControlRow
  readonly first: ControlRow
  readonly fixTurns: number
  readonly stop: 'green' | 'turn_cap' | 'price_cap'
}

/**
 * The blocking gate, by API only (the browser is never a blocking gate). Control, then while it is red: report, fix
 * session, control — bounded in turns (and in price for a probe). `acceptance`: the clauses of the step (entering and
 * restored, targeted sequences) and its removed routes (404); null when the step has neither (a pure screen redesign
 * has no blocking acceptance). `blocking` (probes): every clause in force, targeted and differential.
 */
async function gateLoop(ctx: Ctx, b: Bench, plan: StepPlan, mode: 'acceptance' | 'blocking', maxFixTurns: number, maxUsd: number | null): Promise<GateOutcome | null> {
  const all = new Set(plan.active.map((c) => c.id))
  const seed = controlSeed(b.pairing, plan.index)
  const entering = new Set([...plan.added, ...plan.restored].map((c) => c.id))
  if (mode === 'acceptance' && entering.size === 0 && plan.routes_removed.length === 0) return null
  const scope = b.scope === 'trajectory' ? 'acceptance' : b.scope
  const base: Omit<ControlSpec, 'turn'> = {
    trajectoryId: b.trajectoryId,
    arm: b.arm,
    step: plan,
    persistStep: b.persistStep,
    scope,
    workspaceDir: b.workspaceDir,
    service: b.service,
    seed,
    env: ctx.env,
    httpTargets: mode === 'blocking' ? all : entering,
    differential: mode === 'blocking',
    uiTargets: new Set(),
    removedRoutes: plan.routes_removed,
  }
  let first: ControlRow | null = null
  for (let turn = 0; ; turn += 1) {
    resetToHead(ctx.db, b)
    const control = await runControl(ctx.db, { ...base, turn }, ctx.oracle)
    first ??= control
    if (control.red.length === 0) return { last: control, first, fixTurns: turn, stop: 'green' }
    if (turn >= maxFixTurns) return { last: control, first, fixTurns: turn, stop: 'turn_cap' }
    if (maxUsd !== null && priceOf(ctx.db, b) > maxUsd) return { last: control, first, fixTurns: turn, stop: 'price_cap' }
    const report = reportText(plan.key, turn, control.red)
    saveReport(ctx.db, { trajectoryId: b.trajectoryId, step: b.persistStep, scope, turn }, report)
    await runSession(ctx.db, spec(ctx, b, plan, 'fix', turn + 1, fixPrompt(plan.key, b.instruction, mode === 'blocking', askPo(ctx)), report))
  }
}

/** Split (when enabled), then one delivery session per ticket, in order. Returns the number of delivery sessions. */
async function deliver(ctx: Ctx, b: Bench, plan: StepPlan): Promise<number> {
  emitRequest(ctx, b, plan)
  const bl = ctx.m.split.enabled ? await split(ctx, b, plan) : { tickets: [], valid: false }
  if (!bl.valid || bl.tickets.length === 0) {
    await runSession(ctx.db, spec(ctx, b, plan, 'delivery', 1, deliveryPrompt(plan.key, null, b.instruction, askPo(ctx)), null))
    return 1
  }
  for (const [i, ticket] of bl.tickets.entries()) {
    await runSession(ctx.db, spec(ctx, b, plan, 'delivery', i + 1, deliveryPrompt(plan.key, { rank: i + 1, count: bl.tickets.length, ticket }, b.instruction, askPo(ctx)), null))
  }
  return bl.tickets.length
}

/* ──────────────────────────────────────── measure, incidents, closing ── */

function repoStats(dir: string): Record<string, number> {
  const files = git(dir, ['ls-files']).split('\n').filter((f) => f !== '' && !f.startsWith(`${TRACKER_DIR}/`) && !ENGINE_FILES.has(f) && f !== 'package-lock.json')
  const isTest = (f: string): boolean => /(^|\/)(tests?|__tests__|e2e)\//.test(f) || /\.(test|spec)\.[cm]?[jt]sx?$/.test(f)
  const s = { files: 0, lines: 0, bytes: 0, test_files: 0, test_lines: 0, test_cases: 0, note_files: 0, note_bytes: 0, largest_file_lines: 0 }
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
    s.files += 1
    s.lines += lines
    s.bytes += text.length
    s.largest_file_lines = Math.max(s.largest_file_lines, lines)
    if (isTest(f)) {
      s.test_files += 1
      s.test_lines += lines
      s.test_cases += (text.match(/\b(test|it)\s*(\.\w+\s*)?\(/g) ?? []).length
    } else if (/\.(md|txt)$/i.test(f)) {
      s.note_files += 1
      s.note_bytes += text.length
    }
  }
  return s
}

/** Closes the step and schedules its hidden measure, in one transaction. Nothing of the measure is on the path. */
function closeStep(ctx: Ctx, b: Bench, plan: StepPlan, gate: GateOutcome | null, tickets: number): void {
  resetToHead(ctx.db, b)
  const final = git(b.workspaceDir, ['rev-parse', 'HEAD'])
  psql(
    ctx.db,
    `BEGIN;
INSERT INTO sf_steps(trajectory_id, step, key, step_type, period, revision, final_commit, tickets, acceptance, fix_turns, acceptance_green, repo_stats)
     VALUES (${lit(b.trajectoryId)}, ${String(plan.index)}, ${lit(plan.key)}, ${lit(plan.type)}, ${String(plan.target.period)}, ${String(plan.target.revision)}, ${lit(final)}, ${String(tickets)},
       ${lit(gate === null ? 'none' : 'http')}, ${String(gate?.fixTurns ?? 0)}, ${bool(gate === null || gate.stop === 'green')}, ${jlit(repoStats(b.workspaceDir))})
     ON CONFLICT DO NOTHING;
${scheduleMeasureSql(ctx.m, b.trajectoryId, b.workspaceDir, final, plan.index, 'trajectory', plan)}
COMMIT;`,
  )
}

/* ────────────────────────────────────────────────────── exploratory QA ── */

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
      if (e.name === '.git' || e.name === 'node_modules') continue
      const p = path.join(d, e.name)
      if (e.isDirectory()) walk(p)
      else if (e.isFile() && fs.statSync(p).size < 1_000_000) {
        // A binary file (a screenshot left by the QA agent) read as text holds NUL, which PostgreSQL refuses in jsonb:
        // the whole row would be lost. Keep a marker instead of its content.
        const text = fs.readFileSync(p, 'utf8')
        out[path.relative(dir, p)] = text.includes('\u0000') ? `[binary file, ${String(fs.statSync(p).size)} bytes, content not stored]` : text
      }
    }
  }
  walk(dir)
  return out
}

/**
 * Exploratory QA of step `plan`: while the candidate works on it, a separate agent explores the version delivered at
 * the previous step, deployed apart (its own database, topics and port, from a copy of the delivered commit — never
 * the candidate's working repository). It receives only the URL, the contract, docs/ui.md and the requests emitted up
 * to the previous step. Everything it received and returned is persisted; its report is kept verbatim.
 */
async function exploratoryQa(ctx: Ctx, b: Bench, plan: StepPlan): Promise<void> {
  const q = ctx.m.qa
  if (!q.enabled || plan.index < 2 || (plan.index - 2) % q.every !== 0) return
  const t = lit(b.trajectoryId)
  if (rows(ctx.db, `SELECT 1 AS x FROM sf_qa WHERE trajectory_id = ${t} AND step = ${String(plan.index)}`).length > 0) return
  const prev = ctx.steps[plan.index - 2] as StepPlan
  const explored = rows<{ final_commit: string }>(ctx.db, `SELECT final_commit FROM sf_steps WHERE trajectory_id = ${t} AND step = ${String(prev.index)}`)[0]
  if (explored === undefined) return
  const dir = trajDir(ctx.m, b.trajectoryId)
  const deployDir = path.join(dir, 'qa-deploy')
  const workDir = path.join(dir, 'qa-work')
  const service = await provisionTrajectoryService({ trajectoryId: `${b.trajectoryId}|qa` })
  const persist = (status: string, url: string, prompt: string, inputs: unknown, report: string | null, restarts: number, deploy: unknown): void => {
    psql(
      ctx.db,
      `INSERT INTO sf_qa(trajectory_id, step, explored_step, explored_commit, service_url, prompt, inputs, report, report_found, session_status, service_restarts, deploy)
       VALUES (${t}, ${String(plan.index)}, ${String(prev.index)}, ${lit(explored.final_commit)}, ${lit(url)}, ${lit(prompt)}, ${jlit(inputs)}, ${lit(report ?? '')}, ${bool(report !== null && report.trim() !== '')},
         ${lit(status)}, ${String(restarts)}, ${jlit(deploy)}) ON CONFLICT DO NOTHING;`,
    )
  }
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
      persist('not_deployed', '', '', {}, null, 0, build)
      log(`${b.trajectoryId} ${plan.key}: QA not played, version ${prev.key} does not deploy (${build.stage})`)
      return
    }
    const port = svc.port
    const url = `http://127.0.0.1:${String(port)}`
    // The deployed service is watched: if it goes down (a candidate killing processes by name), it is restarted.
    const watch = (async (): Promise<void> => {
      while (watching) {
        await pause(5000)
        if (!watching) break
        if ((await healthOf(port)) !== 200) {
          try {
            await svc?.stop()
            svc = await startCandidateService({ workspaceDir: deployDir, service, port, sourceEnv: ctx.env })
            restarts += 1
            event(ctx.db, b.trajectoryId, 'qa_service_restarted', { step: plan.index, restarts })
          } catch {
            /* retried at the next round */
          }
        }
      }
    })()
    const prompt = qaPrompt({ url, explored: prev.key })
    // What the QA agent receives: contract and UI document of the explored version, and the requests emitted up to
    // it (no status header, no backlog, no incident, no earlier QA report, nothing of the step in progress).
    const files: Record<string, string> = { ...stepDocs(prev, ctx.oracle), ...trackerFiles({ ...trackerState(ctx.db, b, prev.index, null), backlogs: [], incidents: [], qa: [] }) }
    delete files[SERVICE_PATH]
    delete files[`${TRACKER_DIR}/README.md`]
    for (const f of Object.keys(files)) if (f.startsWith(`${TRACKER_DIR}/tickets/`)) files[f] = (files[f] as string).replace(/^> Status: .*\n\n/, '')
    let status = 'ok'
    try {
      const s = await runSession(ctx.db, {
        trajectoryId: b.trajectoryId,
        step: plan.index,
        scope: 'qa',
        kind: 'qa',
        turn: 0,
        costItem: 'qa',
        workspaceDir: workDir,
        claudeConfigDir: path.join(dir, 'qa-claude'),
        ledgerCampaign: `${b.trajectoryId}|qa`,
        model: q.model,
        effort: q.effort,
        prompt,
        guard: q.guard,
        pidNamespace: ctx.m.session.pid_namespace,
        retries: ctx.m.session.max_retries,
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
      status = 'failed'
      log(`${b.trajectoryId} ${plan.key}: QA session abandoned (${e.message})`)
    }
    let report: string | null = null
    try {
      report = fs.readFileSync(path.join(workDir, QA_REPORT_FILE), 'utf8')
    } catch {
      report = null
    }
    const returned = fs.existsSync(workDir) ? readTree(workDir) : {}
    watching = false
    await watch
    persist(status, url, prompt, { received: files, returned }, report, restarts, build)
  } finally {
    watching = false
    try {
      await (svc as CandidateService | null)?.stop()
    } catch {
      /* already stopped */
    }
  }
}

/* ───────────────────────────────────────────────── snapshots and probes ── */

function snapshot(ctx: Ctx, b: Bench, plan: StepPlan, commit: string): void {
  if (rows(ctx.db, `SELECT 1 AS x FROM sf_snapshots WHERE trajectory_id = ${lit(b.trajectoryId)} AND step = ${String(plan.index)}`).length > 0) return
  const file = path.join(ctx.m.root, 'archives', sha256(b.trajectoryId).slice(0, 24), `${plan.key}.bundle`)
  fs.mkdirSync(path.dirname(file), { recursive: true })
  git(b.workspaceDir, ['bundle', 'create', '--quiet', file, '--all'])
  const buf = fs.readFileSync(file)
  psql(ctx.db, `INSERT INTO sf_snapshots(trajectory_id, step, commit_sha, archive_path, sha256, bytes) VALUES (${lit(b.trajectoryId)}, ${String(plan.index)}, ${lit(commit)}, ${lit(file)}, ${lit(sha256(buf))}, ${String(buf.length)}) ON CONFLICT DO NOTHING;`)
}

/**
 * A probe, on a copy of the repository at the closing commit; it touches neither the workspace nor the measures of
 * the trajectory. `green`: a neutral agent (arm T instruction) must bring every rule in force back to green under
 * the full blocking gate (HTTP and interface); its price is the debt of the repository at that age. `next`: the copy
 * receives the next step of the path, played entirely (split included) under the same gate: the marginal cost of an
 * identical feature. Both are bounded in fix turns and in price; the copy is then discarded.
 */
async function probe(ctx: Ctx, traj: Bench, plan: StepPlan, kind: 'green' | 'next', commit: string, measurer: Measurer): Promise<void> {
  const t = lit(traj.trajectoryId)
  if (rows(ctx.db, `SELECT 1 AS x FROM sf_probes WHERE trajectory_id = ${t} AND step = ${String(plan.index)} AND kind = ${lit(kind)}`).length > 0) return
  const target = kind === 'green' ? plan : ctx.steps[plan.index]
  if (target === undefined) return
  const scope: Scope = kind === 'green' ? 'probe-green' : 'probe-next'
  const dir = path.join(trajDir(ctx.m, traj.trajectoryId), 'probes', `${plan.key}-${kind}`)
  const serviceId = `${traj.trajectoryId}|${scope}|${String(plan.index)}`
  const service = await provisionTrajectoryService({ trajectoryId: serviceId })
  const b: Bench = { ...traj, scope, persistStep: plan.index, workspaceDir: path.join(dir, 'repo'), claudeConfigDir: path.join(dir, 'claude'), ledgerCampaign: serviceId, service, instruction: null, role: ctx.m.probes, skillsDir: null }
  if (head(ctx.db, traj.trajectoryId, headOf(b)) === null || !fs.existsSync(path.join(b.workspaceDir, '.git'))) {
    rmrf(dir)
    fs.mkdirSync(dir, { recursive: true })
    execFileSync('git', ['clone', '--quiet', '--no-hardlinks', traj.workspaceDir, b.workspaceDir], { stdio: ['ignore', 'ignore', 'pipe'] })
    git(b.workspaceDir, ['checkout', '--quiet', '--detach', commit])
    initRepo(b.workspaceDir)
    if (head(ctx.db, traj.trajectoryId, headOf(b)) === null) psql(ctx.db, setHeadSql(traj.trajectoryId, headOf(b), commit))
    else psql(ctx.db, `BEGIN; DELETE FROM sf_heads WHERE trajectory_id = ${t} AND scope = ${lit(headOf(b))}; ${setHeadSql(traj.trajectoryId, headOf(b), commit)} COMMIT;`)
  }
  let tickets = 0
  if (kind === 'next') tickets = await deliver(ctx, b, target)
  const gate = (await gateLoop(ctx, b, target, 'blocking', ctx.m.probes.max_fix_turns, ctx.m.probes.max_usd)) as GateOutcome
  // The interface of the probed repository is measured apart, without blocking: its final commit is archived and
  // scheduled before the copy is discarded.
  resetToHead(ctx.db, b)
  psql(
    ctx.db,
    `BEGIN;
${scheduleMeasureSql(ctx.m, traj.trajectoryId, b.workspaceDir, git(b.workspaceDir, ['rev-parse', 'HEAD']), plan.index, scope, target)}
INSERT INTO sf_probes(trajectory_id, step, kind, status, from_commit, fix_turns, price_usd, initial_red, final_red, detail)
     VALUES (${t}, ${String(plan.index)}, ${lit(kind)}, ${lit(gate.stop)}, ${lit(commit)}, ${String(gate.fixTurns)}, ${num(priceOf(ctx.db, b))},
       ${jlit(gate.first.red.map((r) => `${r.id}@${r.channel}`))}, ${jlit(gate.last.red.map((r) => `${r.id}@${r.channel}`))},
       ${jlit({ target: target.key, period: target.target.period, revision: target.target.revision, tickets, type: target.type })}) ON CONFLICT DO NOTHING;
COMMIT;`,
  )
  measurer.kick()
  log(`${traj.trajectoryId} ${plan.key}: probe ${kind} — ${gate.stop}, ${String(gate.fixTurns)} fix turn(s), $${priceOf(ctx.db, b).toFixed(4)}`)
  await releaseTrajectoryService(service)
  rmrf(dir)
}

/* ────────────────────────────────────────────────────── the trajectory ── */

/** Kills the processes left by a hard stop (detached services) whose working directory is under `dir`. */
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
      /* gone or unreadable */
    }
  }
  for (const p of descendantsOf(roots)) {
    try {
      process.kill(p, 'SIGKILL')
    } catch {
      /* already gone */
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
    const workspaceDir = path.join(dir, 'repo')
    const strays = killStrays(dir)
    const service = await provisionTrajectoryService({ trajectoryId: id })
    initRepo(workspaceDir)
    const b: Bench = { trajectoryId: id, arm: arm.id, pairing: pairingKey(m, rep), scope: 'trajectory', persistStep: 0, workspaceDir, claudeConfigDir: path.join(dir, 'claude'), ledgerCampaign: id, service, instruction: arm.instruction, role: arm, skillsDir: arm.skills_dir }
    psql(
      db,
      `INSERT INTO sf_trajectories(trajectory_id, manifest_id, arm, repetition, pairing_key, steps, workspace_dir)
       VALUES (${lit(id)}, ${lit(m.id)}, ${lit(arm.id)}, ${String(rep)}, ${lit(b.pairing)}, ${String(m.steps)}, ${lit(workspaceDir)}) ON CONFLICT (trajectory_id) DO UPDATE SET steps = EXCLUDED.steps, status = 'running';`,
    )
    if (head(db, id, 'trajectory') === null) psql(db, setHeadSql(id, 'trajectory', git(workspaceDir, ['rev-parse', 'HEAD'])))
    const closed = (): Map<number, string> => new Map(rows<{ step: number; final_commit: string }>(db, `SELECT step, final_commit FROM sf_steps WHERE trajectory_id = ${lit(id)}`).map((r) => [r.step, r.final_commit]))
    event(db, id, 'start', { pid: process.pid, closed_steps: closed().size, stray_processes_killed: strays })
    // Hidden measures: those a hard stop interrupted (or that were never started) are played now, in the background.
    const measurer = new Measurer({ m, db, oracle: ctx.oracle, steps: ctx.steps, env: ctx.env, trajectoryId: id, arm: arm.id, pairing: b.pairing, dir })
    measurer.kick()
    for (const plan of ctx.steps.slice(0, m.steps)) {
      const sb: Bench = { ...b, persistStep: plan.index }
      if (!closed().has(plan.index)) {
        log(`${id}: step ${plan.key} (${plan.type}) — ${String(plan.added.length)} added, ${String(plan.restored.length)} restored, ${String(plan.leaving.length)} leaving`)
        emitRequest(ctx, sb, plan)
        // QA runs for the whole step; a failure of its own never blocks the trajectory.
        const qa = exploratoryQa(ctx, sb, plan).catch((e: unknown) => {
          event(db, id, 'qa_error', { step: plan.index, message: e instanceof Error ? e.message : String(e) })
          log(`${id} ${plan.key}: QA error — ${e instanceof Error ? e.message : String(e)}`)
        })
        try {
          const tickets = await deliver(ctx, sb, plan)
          const gate = await gateLoop(ctx, sb, plan, 'acceptance', m.acceptance.max_fix_turns, null)
          await qa
          closeStep(ctx, sb, plan, gate, tickets)
          measurer.kick()
        } finally {
          await qa
        }
      }
      if (m.probes.steps.includes(plan.index)) {
        const commit = closed().get(plan.index) as string
        snapshot(ctx, sb, plan, commit)
        await probe(ctx, sb, plan, 'green', commit, measurer)
        if (m.probes.next_ticket) await probe(ctx, sb, plan, 'next', commit, measurer)
      }
    }
    // The trajectory is finished only when every measure in progress has ended.
    await measurer.idle()
    measurer.kick()
    await measurer.idle()
    const left = rows<{ n: number }>(db, `SELECT count(*)::int AS n FROM sf_measure_runs WHERE trajectory_id = ${lit(id)} AND status <> 'done'`)[0]?.n ?? 0
    if (left > 0) throw new Error(`${id}: ${String(left)} measure(s) still pending — run the same command again`)
    psql(db, `UPDATE sf_trajectories SET status = 'finished', finished_at = now() WHERE trajectory_id = ${lit(id)};`)
    event(db, id, 'end', {})
    log(`${id}: trajectory finished`)
  } finally {
    lock.stdin?.end()
  }
}

export function contextSteps(m: Manifest): StepPlan[] {
  return planSteps(m.path)
}
