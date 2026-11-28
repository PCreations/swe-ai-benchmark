// One agent session (`claude -p`), launched by `launchClaudeCliPeriod` of @bench/agents, unmodified: same argv, same
// environment allowlist, same private /tmp, same telemetry and same per-call token ledger as F-PLATFORM-NET sessions
// (`launchCandidateSessionWithLedger`, private to @bench/activities, is recomposed here from the same functions).
// What this file adds:
//   - guardrails: turn count and price (arguments appended by the `bin/claude` relay, first in PATH) and duration
//     (a watchdog that kills the process tree of the session);
//   - the PID namespace of the session (relay, `unshare --pid`);
//   - persistence in `sf_sessions`, including for a session stopped by a guardrail;
//   - the count of reads of the `tracker/` directory.
import { randomUUID } from 'node:crypto'
import * as fs from 'node:fs'
import * as path from 'node:path'

import {
  buildTokenLedger,
  isStreamJsonOutput,
  launchClaudeCliPeriod,
  ledgerPriceOfSessions,
  NET_PRICE_TARIFFS,
  openOtlpCollector,
  persistTokenLedger,
  prepareCandidateSessionConfig,
  TOKEN_LEDGER_STATUS_RECONCILED,
  writeTelemetrySettings,
  type ClaudeCliPeriodResult,
} from './bricks.js'
import { event, setHeadSql } from './db.js'
import { ALLOWED_MODELS, type Guard } from './plan.js'
import { childrenWithCwd, git, isObj, jlit, killTree, lit, log, num, psql, rmrf, rows, type Json } from './util.js'

/** ok: ended normally; capped: stopped by the turn or price guardrail; timeout: killed by the duration watchdog. */
export type SessionStatus = 'ok' | 'capped' | 'timeout'

export interface SessionKey {
  readonly trajectoryId: string
  readonly step: number
  /** 'trajectory', 'qa', 'probe-green', 'probe-next'. */
  readonly scope: string
  /** 'split', 'delivery', 'fix', 'qa'. */
  readonly kind: string
  readonly turn: number
}

export interface SessionSpec extends SessionKey {
  /** Cost item of the report: split, build, acceptance, qa, probes. */
  readonly costItem: string
  readonly workspaceDir: string
  readonly claudeConfigDir: string
  /** Identifier under which the token ledger files the session (`campaign_id`). */
  readonly ledgerCampaign: string
  readonly model: string
  readonly effort: string
  readonly prompt: string
  readonly guard: Guard
  readonly pidNamespace: boolean
  readonly retries: number
  readonly commitMessage: string
  /** Source environment of the session (filtered by the allowlist of @bench/agents). */
  readonly env: Record<string, string | undefined>
  /** Skills installed in `<workspace>/.claude/skills/` for this session (absolute source directory), or null: none. */
  readonly skillsDir?: string | null
  /** Tools added to the launcher's fixed list (e.g. `Skill`), through the relay. */
  readonly extraTools?: readonly string[]
  /** The workspace is created by `prepare` without a git repository: initialise one before the session. */
  readonly initRepo?: boolean
  /** Before every attempt: bring the workspace back to its head and write the bench's documents into it. */
  readonly prepare: () => void
}

export interface SessionRow {
  readonly session_id: string
  readonly status: SessionStatus
  readonly commit_sha: string | null
  readonly price_usd: number | null
  readonly kind: string
  readonly turn: number
  /** Final text of the session (`result` of the runtime); only for a session played by this call. */
  readonly resultText?: string
}

export class SessionFailure extends Error {}

/** Named error: the runtime reports a served model other than the requested one, or more than one model. */
export const MODEL_MISMATCH = 'MODEL_MISMATCH'

const keySql = (k: SessionKey): string =>
  `trajectory_id = ${lit(k.trajectoryId)} AND step = ${String(k.step)} AND scope = ${lit(k.scope)} AND kind = ${lit(k.kind)} AND turn = ${String(k.turn)}`

export function readSession(db: string, k: SessionKey): SessionRow | null {
  return rows<SessionRow>(db, `SELECT session_id, status, commit_sha, price_usd, kind, turn FROM sf_sessions WHERE ${keySql(k)}`)[0] ?? null
}

/** The `result` object of a stream-json output (last line of type result), or null. */
function resultOf(raw: string): Json | null {
  let found: Json | null = null
  for (const line of raw.split('\n')) {
    if (!line.includes('"result"')) continue
    try {
      const v = JSON.parse(line) as unknown
      if (isObj(v) && v['type'] === 'result') found = v
    } catch {
      /* truncated line */
    }
  }
  return found
}

/** Price at NET tariffs from `modelUsage` (no per-call tier): fallback when the ledger is not reconciled. */
function priceFromModelUsage(result: Json | null): { price: number | null; usage: Json } {
  const mu = result !== null && isObj(result['modelUsage']) ? result['modelUsage'] : {}
  let price: number | null = 0
  for (const [model, u] of Object.entries(mu)) {
    const t = Object.prototype.hasOwnProperty.call(NET_PRICE_TARIFFS, model) ? NET_PRICE_TARIFFS[model] : undefined
    if (!isObj(u) || t === undefined) {
      price = null
      continue
    }
    const n = (k: string): number => (typeof u[k] === 'number' ? (u[k] as number) : 0)
    if (price !== null) price += (n('inputTokens') * t.input + n('outputTokens') * t.output + n('cacheCreationInputTokens') * t.cache_write_1h + n('cacheReadInputTokens') * t.cache_read) / 1e6
  }
  return { price, usage: mu }
}

export interface ServedModel {
  readonly model: string
  readonly input_tokens: number
  readonly output_tokens: number
  readonly cache_read_tokens: number
  readonly cache_creation_tokens: number
  readonly total_tokens: number
  readonly share: number
  readonly allowlisted: boolean
}

/** Tokens per served model, from the runtime's `modelUsage`. */
export function servedModelDetail(modelUsage: Json): ServedModel[] {
  const rows = Object.entries(modelUsage).map(([model, u]) => {
    const n = (k: string): number => (isObj(u) && typeof u[k] === 'number' ? (u[k] as number) : 0)
    const r = { model, input_tokens: n('inputTokens'), output_tokens: n('outputTokens'), cache_read_tokens: n('cacheReadInputTokens'), cache_creation_tokens: n('cacheCreationInputTokens') }
    return { ...r, total_tokens: r.input_tokens + r.output_tokens + r.cache_read_tokens + r.cache_creation_tokens }
  })
  const all = rows.reduce((a, r) => a + r.total_tokens, 0)
  return rows.map((r) => ({ ...r, share: all > 0 ? r.total_tokens / all : 0, allowlisted: ALLOWED_MODELS.includes(r.model) })).sort((a, b) => b.total_tokens - a.total_tokens)
}

/** Reads of the tracker during a session: tool calls whose target is under `tracker/`, per tool, and distinct files. */
export function trackerReads(raw: string): Record<string, number> {
  const out: Record<string, number> = { Read: 0, Grep: 0, Glob: 0, Bash: 0, files: 0 }
  const files = new Set<string>()
  for (const line of raw.split('\n')) {
    if (!line.includes('tool_use')) continue
    let v: unknown
    try {
      v = JSON.parse(line)
    } catch {
      continue
    }
    const content = isObj(v) && isObj(v['message']) && Array.isArray(v['message']['content']) ? (v['message']['content'] as unknown[]) : []
    for (const b of content) {
      if (!isObj(b) || b['type'] !== 'tool_use' || !isObj(b['input'])) continue
      const name = String(b['name'])
      const input = b['input']
      const target = name === 'Read' ? input['file_path'] : name === 'Grep' ? `${String(input['path'] ?? '')} ${String(input['glob'] ?? '')}` : name === 'Glob' ? `${String(input['path'] ?? '')} ${String(input['pattern'] ?? '')}` : name === 'Bash' ? input['command'] : null
      if (typeof target !== 'string' || !/(^|[\s/"'=])tracker(\/|\b)/.test(target)) continue
      out[name] = (out[name] ?? 0) + 1
      for (const m of target.matchAll(/tracker\/[A-Za-z0-9_./-]+/g)) files.add(m[0])
    }
  }
  out['files'] = files.size
  return out
}

const SKILLS_REL = path.join('.claude', 'skills')
/** Where a resumable skill keeps its progress between sessions (README of the provided skills). */
export const WORK_REL = path.join('.claude', 'work')

/**
 * Restores the skills of the arm in `<workspace>/.claude/skills/` (per-project location, where `claude` discovers
 * them) before every session: whatever the candidate did to them is undone. Each `<name>/SKILL.md` directory of
 * `skillsDir` is copied as is; files at the root of `skillsDir` (a README) are not skills. `.claude/skills/` and
 * `.claude/work/` are excluded from git, so they are in no commit, hence in no probe copy and no QA deployment.
 */
export function installSkills(workspaceDir: string, skillsDir: string | null): void {
  if (skillsDir === null) return
  const target = path.join(workspaceDir, SKILLS_REL)
  rmrf(target)
  fs.mkdirSync(target, { recursive: true })
  for (const e of fs.readdirSync(skillsDir, { withFileTypes: true })) {
    if (e.isDirectory() && fs.existsSync(path.join(skillsDir, e.name, 'SKILL.md'))) fs.cpSync(path.join(skillsDir, e.name), path.join(target, e.name), { recursive: true })
  }
  const exclude = path.join(workspaceDir, '.git', 'info', 'exclude')
  const cur = fs.existsSync(exclude) ? fs.readFileSync(exclude, 'utf8') : ''
  const missing = ['.claude/skills/', '.claude/work/'].filter((l) => !cur.split('\n').includes(l))
  if (missing.length > 0) fs.writeFileSync(exclude, `${cur}${cur.endsWith('\n') || cur === '' ? '' : '\n'}${missing.join('\n')}\n`)
  for (const rel of ['.claude/skills', '.claude/work']) git(workspaceDir, ['rm', '-r', '--cached', '--quiet', '--ignore-unmatch', '--', rel], { allowFail: true })
}

function readTree(dir: string): Record<string, string> {
  const out: Record<string, string> = {}
  const walk = (d: string): void => {
    for (const e of fs.readdirSync(d, { withFileTypes: true })) {
      const f = path.join(d, e.name)
      if (e.isDirectory()) walk(f)
      else if (e.isFile() && fs.statSync(f).size < 2_000_000) out[path.relative(dir, f)] = fs.readFileSync(f, 'utf8')
    }
  }
  if (fs.existsSync(dir)) walk(dir)
  return out
}

/**
 * `.claude/work/` of a skills arm survives from one session to the next of the same workspace, but is in no commit.
 * It is saved with every persisted session (`sf_work_state`, same transaction) and restored from there before every
 * session: a session replayed after a hard stop starts from the state the previous persisted session left.
 */
function restoreWorkState(db: string, spec: SessionSpec): void {
  const dir = path.join(spec.workspaceDir, WORK_REL)
  rmrf(dir)
  const saved = rows<{ files: Record<string, string> }>(db, `SELECT files FROM sf_work_state WHERE trajectory_id = ${lit(spec.trajectoryId)} AND scope = ${lit(headScope(spec))}`)[0]
  for (const [rel, text] of Object.entries(saved?.files ?? {})) {
    const f = path.join(dir, rel)
    fs.mkdirSync(path.dirname(f), { recursive: true })
    fs.writeFileSync(f, text)
  }
}

/** `status` of the workflow state files (`blocked`, `in-progress`, `complete`), by file; {} when there is none. */
export function workflowStatuses(files: Record<string, string>): Record<string, string> {
  const out: Record<string, string> = {}
  for (const [rel, text] of Object.entries(files)) {
    if (!rel.endsWith('.json')) continue
    try {
      const v = JSON.parse(text) as unknown
      if (isObj(v) && typeof v['status'] === 'string') out[rel] = v['status']
    } catch {
      out[rel] = 'unreadable'
    }
  }
  return out
}

/** Calls of the arm's extra tools (name and input), from the raw stream. */
export function extraToolCalls(raw: string, extra: readonly string[]): { name: string; input: unknown }[] {
  const out: { name: string; input: unknown }[] = []
  if (extra.length === 0) return out
  for (const line of raw.split('\n')) {
    if (!line.includes('tool_use')) continue
    try {
      const v = JSON.parse(line) as unknown
      const content = isObj(v) && isObj(v['message']) && Array.isArray(v['message']['content']) ? (v['message']['content'] as unknown[]) : []
      for (const b of content) if (isObj(b) && b['type'] === 'tool_use' && extra.includes(String(b['name']))) out.push({ name: String(b['name']), input: b['input'] })
    } catch {
      /* truncated line */
    }
  }
  return out
}

/**
 * View of a session handed to the NET token ledger when the arm has extra tools. The ledger refuses a session whose
 * `system/init` exposes a tool outside its fixed list, and has no category for such a tool. Rather than modifying
 * the ledger, the extra tool is renamed `Read` in this view (in `system/init`, in `tool_use` blocks — whose input
 * becomes a `file_path` under `skills/` — and in the telemetry events): token counts per call are untouched, and
 * the cost of these calls lands in the reading categories. The real calls are kept in `sf_sessions.skill_calls`.
 */
export function ledgerView(raw: string, logs: readonly unknown[], extra: readonly string[]): { raw: string; logs: readonly unknown[] } {
  if (extra.length === 0) return { raw, logs }
  const lines = raw.split('\n').map((line) => {
    if (!extra.some((t) => line.includes(`"${t}"`))) return line
    let v: unknown
    try {
      v = JSON.parse(line)
    } catch {
      return line
    }
    if (!isObj(v)) return line
    if (v['type'] === 'system' && Array.isArray(v['tools'])) v['tools'] = (v['tools'] as unknown[]).filter((t) => !extra.includes(String(t)))
    const content = isObj(v['message']) && Array.isArray(v['message']['content']) ? (v['message']['content'] as unknown[]) : []
    for (const b of content) {
      if (isObj(b) && b['type'] === 'tool_use' && extra.includes(String(b['name']))) {
        const input = isObj(b['input']) ? b['input'] : {}
        b['input'] = { file_path: `skills/${String(input['skill'] ?? input['name'] ?? b['name'])}/SKILL.md` }
        b['name'] = 'Read'
      }
    }
    return JSON.stringify(v)
  })
  const rename = (x: unknown): unknown => {
    if (Array.isArray(x)) return x.map(rename)
    if (!isObj(x)) return x
    if (x['key'] === 'tool_name' && isObj(x['value']) && typeof x['value']['stringValue'] === 'string' && extra.includes(x['value']['stringValue'])) return { ...x, value: { ...x['value'], stringValue: 'Read' } }
    return Object.fromEntries(Object.entries(x).map(([k, y]) => [k, rename(y)]))
  }
  return { raw: lines.join('\n'), logs: logs.map(rename) }
}

function commitAll(dir: string, message: string): string {
  git(dir, ['add', '-A'])
  git(dir, ['commit', '--quiet', '--allow-empty', '-m', message])
  return git(dir, ['rev-parse', 'HEAD'])
}

/**
 * Settings passed to every session (`--settings`, one line): the skills that ship with the CLI are removed, so that
 * a session sees the skills of its arm and no other. `disableBundledSkills` (and its environment twin) removes the
 * bundled ones; the few that survive that switch, and the built-in prompt commands the model could otherwise invoke,
 * are turned off by name. Checked after every session against the runtime's own list (SKILLS_LEAK).
 */
export const HIDE_OTHER_SKILLS_SETTINGS = JSON.stringify({
  disableBundledSkills: true,
  env: { CLAUDE_CODE_DISABLE_BUNDLED_SKILLS: '1' },
  skillOverrides: { design: 'off', doctor: 'off', 'plugin-authoring': 'off', init: 'off', 'security-review': 'off' },
})
export const SKILLS_LEAK = 'SKILLS_LEAK'

/** Skills the runtime announces to the session (init event of the stream), or null when the stream has no init event. */
export function visibleSkills(raw: string): string[] | null {
  for (const line of raw.split('\n')) {
    if (!line.includes('"init"')) continue
    try {
      const v = JSON.parse(line) as unknown
      if (isObj(v) && v['subtype'] === 'init' && Array.isArray(v['skills'])) return (v['skills'] as unknown[]).map(String).sort()
    } catch {
      /* truncated line */
    }
  }
  return null
}

/** Names of the skills installed for an arm (`<name>/SKILL.md` directories), sorted; none without a skills folder. */
export function armSkillNames(skillsDir: string | null): string[] {
  if (skillsDir === null) return []
  return fs.readdirSync(skillsDir, { withFileTypes: true }).filter((e) => e.isDirectory() && fs.existsSync(path.join(skillsDir, e.name, 'SKILL.md'))).map((e) => e.name).sort()
}

/** Arguments the `claude` relay appends to the session (one per line), and the PID-namespace flag. */
function writeGuardFiles(claudeConfigDir: string, guard: Guard, pidNamespace: boolean, extraTools: readonly string[]): void {
  fs.mkdirSync(claudeConfigDir, { recursive: true })
  fs.writeFileSync(path.join(claudeConfigDir, 'sf-session.args'), `--max-turns\n${String(guard.max_turns)}\n--max-budget-usd\n${String(guard.max_usd)}\n--settings\n${HIDE_OTHER_SKILLS_SETTINGS}\n`)
  const tools = path.join(claudeConfigDir, 'sf-session.tools')
  if (extraTools.length > 0) fs.writeFileSync(tools, `${extraTools.join(',')}\n`)
  else fs.rmSync(tools, { force: true })
  const flag = path.join(claudeConfigDir, 'sf-session.pidns')
  if (pidNamespace) fs.writeFileSync(flag, '1\n')
  else fs.rmSync(flag, { force: true })
}

/**
 * Plays the session unless it is already persisted; returns its row. A persisted session is never replayed.
 * A session stopped by a guardrail (turns, price, duration) is persisted with whatever the agent left: the work is
 * committed and the step goes on. Any other failure (authentication, unreadable output, unreconciled ledger...) is
 * not persisted: the workspace is brought back to its head and the session replayed, at most `retries` times.
 */
export async function runSession(db: string, spec: SessionSpec): Promise<SessionRow> {
  const done = readSession(db, spec)
  if (done !== null) return done
  const label = `${spec.trajectoryId} step ${String(spec.step)} ${spec.scope}/${spec.kind}#${String(spec.turn)}`
  let lastReason = ''
  for (let attempt = 1; attempt <= spec.retries + 1; attempt += 1) {
    spec.prepare()
    if (spec.initRepo === true && !fs.existsSync(path.join(spec.workspaceDir, '.git'))) {
      git(spec.workspaceDir, ['init', '--quiet'])
      git(spec.workspaceDir, ['commit', '--quiet', '--allow-empty', '-m', 'no-net: empty repository'])
    }
    writeGuardFiles(spec.claudeConfigDir, spec.guard, spec.pidNamespace, spec.extraTools ?? [])
    installSkills(spec.workspaceDir, spec.skillsDir ?? null)
    if ((spec.skillsDir ?? null) !== null) restoreWorkState(db, spec)
    const tmpRoot = path.resolve(spec.workspaceDir, '.git', 'bench-tmp')
    rmrf(tmpRoot)
    const sessionTmpDir = path.join(tmpRoot, randomUUID())
    fs.mkdirSync(sessionTmpDir, { recursive: true })
    const startedAt = new Date()
    const collector = await openOtlpCollector()
    let session: ClaudeCliPeriodResult
    let otel: Awaited<ReturnType<typeof collector.close>>
    let timedOut = false
    const watchdog = setTimeout(() => {
      timedOut = true
      const pids = childrenWithCwd(spec.workspaceDir)
      log(`${label}: maximum duration reached, stopping the session (pids ${pids.join(',')})`)
      killTree(pids)
    }, spec.guard.max_minutes * 60_000)
    try {
      prepareCandidateSessionConfig({ workspaceDir: spec.workspaceDir, claudeConfigDir: spec.claudeConfigDir, testHook: null })
      writeTelemetrySettings(spec.claudeConfigDir, collector.endpoint)
      session = await launchClaudeCliPeriod({
        workspaceDir: spec.workspaceDir,
        model: spec.model,
        prompt: spec.prompt,
        effort: spec.effort,
        env: spec.env,
        claudeConfigDir: spec.claudeConfigDir,
        sessionTmpDir,
        outputFormat: 'stream-json',
      })
    } finally {
      clearTimeout(watchdog)
      otel = await collector.close()
      rmrf(sessionTmpDir)
    }
    const raw = session.raw ?? ''
    const result = resultOf(raw)
    const stream = raw !== '' && isStreamJsonOutput(raw)
    let ledgerStatus: string | null = null
    if (stream) {
      // The NET ledger only knows its seven tools. Extra tools of the arm are presented to it as `Read` (see
      // `ledgerView`); the raw stream and telemetry are persisted untouched.
      const view = ledgerView(raw, otel.logs, spec.extraTools ?? [])
      const ledger = buildTokenLedger(view.raw, view.logs)
      persistTokenLedger(db, { campaignId: spec.ledgerCampaign, ledger, rawStream: raw, otel })
      ledgerStatus = ledger.status
    }
    const subtype = result !== null && typeof result['subtype'] === 'string' ? result['subtype'] : ''
    const capped = /^error_max_(turns|budget)/.test(subtype)
    let status: SessionStatus | null = null
    if (session.ok && ledgerStatus === TOKEN_LEDGER_STATUS_RECONCILED) status = 'ok'
    else if (timedOut) status = 'timeout'
    else if (capped) status = 'capped'
    // The model actually served, as the runtime reports it: it must be the requested one, and no other model may
    // appear. A model fallback never passes silently: the attempt is invalid (MODEL_MISMATCH) and is not used.
    const mu0 = priceFromModelUsage(result)
    const served = Object.keys(mu0.usage).sort()
    // Per model: tokens by kind, share of all tokens, and whether the model is on the allowlist — recorded with a
    // refused attempt so the rule can be judged quickly after the first real session.
    const perModel = servedModelDetail(mu0.usage)
    const requestedShare = perModel.find((x) => x.model === spec.model)?.share ?? 0
    let error: string | null = null
    const seenSkills = visibleSkills(raw)
    const allowedSkills = armSkillNames(spec.skillsDir ?? null)
    const leaked = seenSkills === null ? null : seenSkills.filter((n) => !allowedSkills.includes(n))
    // (No model at all in a session that failed anyway is a plain failure, not a mismatch.)
    if (result !== null && (served.length !== 1 || served[0] !== spec.model) && (served.length > 0 || session.ok)) {
      error = MODEL_MISMATCH
      const others = perModel.filter((x) => x.model !== spec.model)
      lastReason =
        `${MODEL_MISMATCH}: requested ${spec.model} carries ${(requestedShare * 100).toFixed(2)}% of the tokens; ` +
        (others.length === 0 ? 'the runtime reports no model' : `other models: ${others.map((x) => `${x.model} (${String(x.total_tokens)} tokens, ${(x.share * 100).toFixed(2)}%, ${x.allowlisted ? 'on' : 'NOT on'} the allowlist)`).join(', ')}`)
    } else if (result !== null && session.ok && leaked !== null && leaked.length > 0) {
      // A session must see the skills of its arm and no other: otherwise the attempt is invalid and is not used.
      error = SKILLS_LEAK
      lastReason = `${SKILLS_LEAK}: the session saw skills that are not those of its arm: ${leaked.join(', ')}`
    } else if (status === null) {
      error = session.ok ? 'LEDGER_NOT_RECONCILED' : 'SESSION_FAILED'
      lastReason = session.ok ? `token ledger not reconciled (${String(ledgerStatus)})` : session.reason
    }
    if (error !== null) {
      psql(
        db,
        `INSERT INTO sf_invalid_sessions(trajectory_id, step, scope, kind, turn, attempt, error, detail, requested_model, served_models, session_id, usage, price_usd)
         VALUES (${lit(spec.trajectoryId)}, ${String(spec.step)}, ${lit(spec.scope)}, ${lit(spec.kind)}, ${String(spec.turn)}, ${String(attempt)}, ${lit(error)}, ${lit(lastReason)}, ${lit(spec.model)},
           ${jlit(perModel)}, ${lit(result !== null && typeof result['session_id'] === 'string' ? result['session_id'] : null)}, ${jlit(mu0.usage)}, ${num(mu0.price)});`,
      )
      event(db, spec.trajectoryId, 'session_failed', { step: spec.step, scope: spec.scope, kind: spec.kind, turn: spec.turn, attempt, error, reason: lastReason })
      log(`${label}: failed (${lastReason}), attempt ${String(attempt)}`)
      // A session that fails outright (the CLI exits non-zero within seconds: an outage of the service, a usage limit)
      // is not replayed at once: three attempts in ten seconds all meet the same outage and stop the trajectory.
      // Pause 1, then 5, then 15 minutes. Other errors (model, ledger, skills) are replayed immediately.
      if (error === 'SESSION_FAILED' && attempt <= spec.retries) await new Promise((r) => setTimeout(r, [60_000, 300_000, 900_000][Math.min(attempt - 1, 2)]))
      continue
    }
    if (status === null) throw new Error(`${label}: no status and no error`)
    const sessionId = (session.ok ? session.sessionId : result !== null && typeof result['session_id'] === 'string' ? result['session_id'] : '') || `no-id-${randomUUID()}`
    let price: number | null = null
    let basis = 'ledger'
    if (ledgerStatus === TOKEN_LEDGER_STATUS_RECONCILED) {
      try {
        price = ledgerPriceOfSessions(db, [sessionId]).get(sessionId) ?? null
      } catch (e) {
        basis = `unknown (${(e as Error).message.slice(0, 120)})`
      }
    }
    const mu = priceFromModelUsage(result)
    if (price === null && basis === 'ledger') {
      price = mu.price
      basis = mu.price === null ? 'unknown' : 'model_usage'
    }
    const sha = commitAll(spec.workspaceDir, spec.commitMessage)
    const skillsArm = (spec.skillsDir ?? null) !== null
    const work = skillsArm ? readTree(path.join(spec.workspaceDir, WORK_REL)) : {}
    psql(
      db,
      `BEGIN;
INSERT INTO sf_sessions(trajectory_id, step, scope, kind, turn, cost_item, session_id, status, failure_reason, model, effort, prompt, commit_sha, usage, price_usd,
  price_basis, ledger_status, served_models, num_turns, duration_ms, tracker_reads, skill_calls, skills_arm, work_state, workflow_status, ledger_campaign, attempts, started_at)
VALUES (${lit(spec.trajectoryId)}, ${String(spec.step)}, ${lit(spec.scope)}, ${lit(spec.kind)}, ${String(spec.turn)}, ${lit(spec.costItem)}, ${lit(sessionId)}, ${lit(status)},
  ${lit(session.ok ? null : `${session.reason}${subtype !== '' ? ` [${subtype}]` : ''}`)}, ${lit(spec.model)}, ${lit(spec.effort)}, ${lit(spec.prompt)}, ${lit(sha)}, ${jlit(mu.usage)}, ${num(price)},
  ${lit(basis)}, ${lit(ledgerStatus)}, ${jlit(served)}, ${num(result !== null && typeof result['num_turns'] === 'number' ? result['num_turns'] : null)}, ${String(Date.now() - startedAt.getTime())},
  ${jlit(trackerReads(raw))}, ${jlit(extraToolCalls(raw, spec.extraTools ?? []))}, ${skillsArm ? 'true' : 'false'}, ${jlit(work)}, ${jlit(workflowStatuses(work))}, ${lit(spec.ledgerCampaign)}, ${String(attempt)}, ${lit(startedAt.toISOString())});
${setHeadSql(spec.trajectoryId, headScope(spec), sha)}
${skillsArm ? `INSERT INTO sf_work_state(trajectory_id, scope, files) VALUES (${lit(spec.trajectoryId)}, ${lit(headScope(spec))}, ${jlit(work)}) ON CONFLICT (trajectory_id, scope) DO UPDATE SET files = EXCLUDED.files, updated_at = now();` : ''}
COMMIT;`,
    )
    log(`${label}: ${status}, ${price === null ? 'price unknown' : `$${price.toFixed(4)}`}, commit ${sha.slice(0, 8)}`)
    return { session_id: sessionId, status, commit_sha: sha, price_usd: price, kind: spec.kind, turn: spec.turn, resultText: result !== null && typeof result['result'] === 'string' ? result['result'] : '' }
  }
  throw new SessionFailure(`${label}: session failed after ${String(spec.retries + 1)} attempt(s) — ${lastReason}`)
}

/** Head scope of a workspace: the trajectory's, or that of a probe / of the QA of one step. */
export const headScope = (k: { scope: string; step: number }): string => (k.scope === 'trajectory' ? 'trajectory' : `${k.scope}|${String(k.step)}`)
