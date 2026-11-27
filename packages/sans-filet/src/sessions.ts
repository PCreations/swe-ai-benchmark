// Une session d'agent (`claude -p`), lancee par `launchClaudeCliPeriod` de @bench/agents sans le modifier :
// meme argv, meme liste blanche d'environnement, meme /tmp prive, meme telemetrie et meme grand livre par
// appel que les sessions de F-PLATFORM-NET (`launchCandidateSessionWithLedger`, prive dans @bench/activities,
// recompose ici a partir des memes fonctions). Ce que ce fichier ajoute :
//   - les garde-fous : nombre de tours et prix (arguments ajoutes par le relais `bin/claude`, en tete du PATH),
//     duree (chien de garde qui tue l'arbre de processus de la session) ;
//   - l'espace de noms de processus de la session (relais, `unshare --pid`) ;
//   - la persistance dans `sf_sessions`, y compris d'une session arretee par un garde-fou ;
//   - le compte des lectures du suivi `tracker/`.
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
import type { Guard } from './plan.js'
import { bool, childrenWithCwd, git, isObj, jlit, killTree, lit, log, num, psql, rmrf, rows, type Json } from './util.js'

export type SessionStatus = 'ok' | 'plafonnee' | 'duree'

export interface SessionKey {
  readonly trajectoryId: string
  readonly step: number
  /** 'trajectoire', 'qa', 'sonde-vert', 'sonde-ticket'. */
  readonly scope: string
  readonly kind: string
  readonly turn: number
}

export interface SessionSpec extends SessionKey {
  readonly poste: string
  readonly workspaceDir: string
  readonly claudeConfigDir: string
  /** Identifiant sous lequel le grand livre range la session (`campaign_id`). */
  readonly ledgerCampaign: string
  readonly model: string
  readonly effort: string | null
  readonly prompt: string
  readonly guard: Guard
  readonly pidNamespace: boolean
  readonly retries: number
  readonly commitMessage: string
  /** Environnement source de la session (filtre par la liste blanche de @bench/agents). */
  readonly env: Record<string, string | undefined>
  /** Avant chaque tentative : ramener l'espace a sa tete et y ecrire les documents du banc. */
  readonly prepare: () => void
}

export interface SessionRow {
  readonly session_id: string
  readonly status: SessionStatus
  readonly commit_sha: string | null
  readonly price_usd: number | null
  readonly kind: string
  readonly turn: number
}

export class SessionFailure extends Error {}

const keySql = (k: SessionKey): string =>
  `trajectory_id = ${lit(k.trajectoryId)} AND step = ${String(k.step)} AND scope = ${lit(k.scope)} AND kind = ${lit(k.kind)} AND turn = ${String(k.turn)}`

export function readSession(db: string, k: SessionKey): SessionRow | null {
  return rows<SessionRow>(db, `SELECT session_id, status, commit_sha, price_usd, kind, turn FROM sf_sessions WHERE ${keySql(k)}`)[0] ?? null
}

/** L'objet `result` d'un flux stream-json (derniere ligne de type result), ou null. */
function resultOf(raw: string): Json | null {
  let found: Json | null = null
  for (const line of raw.split('\n')) {
    if (!line.includes('"result"')) continue
    try {
      const v = JSON.parse(line) as unknown
      if (isObj(v) && v['type'] === 'result') found = v
    } catch {
      /* ligne tronquee */
    }
  }
  return found
}

/** Prix au tarif NET depuis `modelUsage` (sans palier par appel) : repli quand le grand livre n'est pas reconcilie. */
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

/** Lectures du suivi pendant la session : appels d'outils dont la cible est sous `tracker/`. */
export function trackerReads(raw: string): Record<string, number> {
  const out: Record<string, number> = { Read: 0, Grep: 0, Glob: 0, Bash: 0, fichiers: 0 }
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
  out['fichiers'] = files.size
  return out
}

function commitAll(dir: string, message: string): string {
  git(dir, ['add', '-A'])
  git(dir, ['commit', '--quiet', '--allow-empty', '-m', message])
  return git(dir, ['rev-parse', 'HEAD'])
}

/** Arguments que le relais `claude` ajoute a la session (un par ligne), et drapeau d'espace de noms. */
function writeGuardFiles(claudeConfigDir: string, guard: Guard, pidNamespace: boolean): void {
  fs.mkdirSync(claudeConfigDir, { recursive: true })
  fs.writeFileSync(path.join(claudeConfigDir, 'sf-session.args'), `--max-turns\n${String(guard.max_tours)}\n--max-budget-usd\n${String(guard.max_usd)}\n`)
  const flag = path.join(claudeConfigDir, 'sf-session.pidns')
  if (pidNamespace) fs.writeFileSync(flag, '1\n')
  else fs.rmSync(flag, { force: true })
}

/**
 * Joue la session si elle n'est pas deja persistee ; rend sa ligne. Une session persistee n'est jamais rejouee.
 * Une session arretee par un garde-fou (tours, prix, duree) est persistee avec ce que l'agent a laisse : le
 * travail est commis et l'etape continue. Tout autre echec (authentification, sortie illisible, grand livre non
 * reconcilie...) n'est pas persiste : l'espace est ramene a sa tete et la session rejouee, `retries` fois au plus.
 */
export async function runSession(db: string, spec: SessionSpec): Promise<SessionRow> {
  const done = readSession(db, spec)
  if (done !== null) return done
  let lastReason = ''
  for (let attempt = 1; attempt <= spec.retries + 1; attempt += 1) {
    spec.prepare()
    writeGuardFiles(spec.claudeConfigDir, spec.guard, spec.pidNamespace)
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
      log(`${spec.trajectoryId} ${spec.scope}/${spec.kind}#${String(spec.turn)} : duree maximale atteinte, arret de la session (pids ${pids.join(',')})`)
      killTree(pids)
    }, spec.guard.max_minutes * 60_000)
    try {
      prepareCandidateSessionConfig({ workspaceDir: spec.workspaceDir, claudeConfigDir: spec.claudeConfigDir, testHook: null })
      writeTelemetrySettings(spec.claudeConfigDir, collector.endpoint)
      session = await launchClaudeCliPeriod({
        workspaceDir: spec.workspaceDir,
        model: spec.model,
        prompt: spec.prompt,
        effort: spec.effort ?? undefined,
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
      const ledger = buildTokenLedger(raw, otel.logs)
      persistTokenLedger(db, { campaignId: spec.ledgerCampaign, ledger, rawStream: raw, otel })
      ledgerStatus = ledger.status
    }
    const subtype = result !== null && typeof result['subtype'] === 'string' ? result['subtype'] : ''
    const capped = /^error_max_(turns|budget)/.test(subtype)
    let status: SessionStatus | null = null
    if (session.ok && ledgerStatus === TOKEN_LEDGER_STATUS_RECONCILED) status = 'ok'
    else if (timedOut) status = 'duree'
    else if (capped) status = 'plafonnee'
    if (status === null) {
      lastReason = session.ok ? `grand livre non reconcilie (${String(ledgerStatus)})` : session.reason
      event(db, spec.trajectoryId, 'session_echec', { step: spec.step, scope: spec.scope, kind: spec.kind, turn: spec.turn, attempt, reason: lastReason })
      log(`${spec.trajectoryId} ${spec.scope}/${spec.kind}#${String(spec.turn)} etape ${String(spec.step)} : echec (${lastReason}), tentative ${String(attempt)}`)
      continue
    }
    const sessionId = (session.ok ? session.sessionId : result !== null && typeof result['session_id'] === 'string' ? result['session_id'] : '') || `sans-id-${randomUUID()}`
    let price: number | null = null
    let basis = 'grand_livre'
    if (ledgerStatus === TOKEN_LEDGER_STATUS_RECONCILED) {
      try {
        price = ledgerPriceOfSessions(db, [sessionId]).get(sessionId) ?? null
      } catch (e) {
        basis = `inconnu (${(e as Error).message.slice(0, 120)})`
      }
    }
    const mu = priceFromModelUsage(result)
    if (price === null && basis === 'grand_livre') {
      price = mu.price
      basis = mu.price === null ? 'inconnu' : 'model_usage'
    }
    const sha = commitAll(spec.workspaceDir, spec.commitMessage)
    psql(
      db,
      `BEGIN;
INSERT INTO sf_sessions(trajectory_id, step, scope, kind, turn, poste, session_id, status, failure_reason, model, effort, prompt, commit_sha, usage, price_usd,
  price_basis, ledger_status, num_turns, duration_ms, tracker_reads, ledger_campaign, attempts, started_at)
VALUES (${lit(spec.trajectoryId)}, ${String(spec.step)}, ${lit(spec.scope)}, ${lit(spec.kind)}, ${String(spec.turn)}, ${lit(spec.poste)}, ${lit(sessionId)}, ${lit(status)},
  ${lit(session.ok ? null : `${session.reason}${subtype !== '' ? ` [${subtype}]` : ''}`)}, ${lit(spec.model)}, ${lit(spec.effort)}, ${lit(spec.prompt)}, ${lit(sha)}, ${jlit(mu.usage)}, ${num(price)},
  ${lit(basis)}, ${lit(ledgerStatus)}, ${num(result !== null && typeof result['num_turns'] === 'number' ? result['num_turns'] : null)}, ${String(Date.now() - startedAt.getTime())},
  ${jlit(trackerReads(raw))}, ${lit(spec.ledgerCampaign)}, ${String(attempt)}, ${lit(startedAt.toISOString())});
${setHeadSql(spec.trajectoryId, headScope(spec), sha)}
COMMIT;`,
    )
    log(`${spec.trajectoryId} etape ${String(spec.step)} ${spec.scope}/${spec.kind}#${String(spec.turn)} : ${status}, ${price === null ? 'prix inconnu' : `${price.toFixed(4)} $`}, commit ${sha.slice(0, 8)}`)
    return { session_id: sessionId, status, commit_sha: sha, price_usd: price, kind: spec.kind, turn: spec.turn }
  }
  throw new SessionFailure(`${spec.trajectoryId} etape ${String(spec.step)} ${spec.scope}/${spec.kind}#${String(spec.turn)} : session en echec apres ${String(spec.retries + 1)} tentative(s) — ${lastReason}`)
}

/** Portee de la tete d'un espace : celui de la trajectoire, ou celui d'une sonde / de la QA d'une etape. */
export const headScope = (k: { scope: string; step: number }): string => (k.scope === 'trajectoire' ? 'trajectoire' : `${k.scope}|${String(k.step)}`)

export { bool }
