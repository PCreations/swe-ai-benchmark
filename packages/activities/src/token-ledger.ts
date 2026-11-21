// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — T90 : le grand livre des jetons de chaque session du
// candidat (ADR-027 decision 3 et bloc T90 ; contrat fixe par la section II de
// acceptance/T90.spec.ts).
//
// CE QUE CE FICHIER FAIT, POUR UNE SESSION `claude -p` DU CANDIDAT :
//
//   TELEMETRIE (II.1). Un collecteur OTLP HTTP/JSON PROPRE a la session est
//   ouvert sur 127.0.0.1 (port ephemere) ; il accepte `POST /v1/logs` et
//   `POST /v1/metrics` (2xx) et conserve chaque corps tel que recu. Avant la
//   session, la cle `env` de `$CLAUDE_CONFIG_DIR/settings.json` (dossier de
//   configuration de la trajectoire, T78/T89) recoit EXACTEMENT les quatre
//   variables de telemetrie, les autres cles du fichier etant preservees.
//   L'environnement du PROCESSUS n'est jamais touche : T78 et T89 l'egalent a
//   leur liste blanche, et la CLI fusionne d'elle-meme la cle `env` de son
//   settings.json. Le collecteur n'est ferme qu'apres la fin du processus,
//   une fois ses derniers envois recus.
//
//   GRAND LIVRE (II.2 a II.5). Depuis le flux `stream-json` (stdout complet) et
//   les evenements OTEL `api_request`, `tool_decision` et `tool_result` :
//   une ligne par appel au modele (comptes d'`api_request`, jamais ceux du
//   flux, dont la sortie est sous-comptee), une ligne par outil rattachee a son
//   appel EMETTEUR par `request_id`, la ventilation par categorie en cout
//   direct et en cout de persistance, et la reconciliation exacte avec
//   `modelUsage`. Un `api_request` manquant, un outil inconnu ou une somme
//   differente de `modelUsage` sont des ECHECS NOMMES : la session garde ses
//   donnees brutes, n'a aucune ligne dans les trois autres tables, et la
//   periode echoue en citant le code.
//
//   APPELS REJETES (II.6). Un `tool_use` dont le `tool_result` du flux est en
//   erreur et contient `No such tool available` n'a pas ete execute par la CLI :
//   ce n'est pas un outil inconnu. Il est classe d'apres l'outil autorise de meme
//   nom sans la casse (sinon `texte`), marque `rejected`, rattache a son appel
//   emetteur, et ventile comme tout outil (son resultat est le message de la CLI).
// ─────────────────────────────────────────────────────────────────────────────
import { execFileSync } from 'node:child_process'
import * as fs from 'node:fs'
import * as http from 'node:http'
import type { AddressInfo } from 'node:net'
import * as os from 'node:os'
import * as path from 'node:path'
import * as zlib from 'node:zlib'

import { PSQL_MAX_BUFFER } from './psql-buffer.js'

/* ══════════════════════════════════════════ noms fixes par II ═══════════ */

export const TOKEN_LEDGER_SESSIONS_TABLE = 'bench_token_ledger_sessions'
export const TOKEN_LEDGER_TABLE = 'bench_token_ledger'
export const TOKEN_LEDGER_TOOLS_TABLE = 'bench_token_ledger_tools'
export const TOKEN_LEDGER_COSTS_TABLE = 'bench_token_ledger_costs'

export const TOKEN_LEDGER_STATUS_RECONCILED = 'reconcilie'
/** II.5, dans l'ordre de priorite. */
export const TOKEN_LEDGER_FAILURE_CODES = [
  'api_request_manquant',
  'outil_inconnu',
  'somme_differente_de_model_usage',
  /** SC-011 : l'init du flux annonce un outil hors de la liste autorisee. */
  'outils_exposes',
] as const
export type TokenLedgerFailureCode = (typeof TOKEN_LEDGER_FAILURE_CODES)[number]
export type TokenLedgerStatus = typeof TOKEN_LEDGER_STATUS_RECONCILED | TokenLedgerFailureCode

export const TOKEN_LEDGER_CATEGORIES = [
  'Read',
  'Grep',
  'Glob',
  'Edit',
  'Write',
  'Bash:tests',
  'Bash:serveur',
  'Bash:autre',
  'Task:Explore',
  'Task:autre',
  'texte',
] as const
export type TokenLedgerCategory = (typeof TOKEN_LEDGER_CATEGORIES)[number]

const KNOWN_TOOLS = new Set(['Read', 'Grep', 'Glob', 'Edit', 'Write', 'Bash', 'Task'])
/** II.6 -- marque du tool_result que la CLI rend pour un outil inexistant. */
const REJECTED_TOOL_MARK = 'No such tool available'
/** II.3 -- commandes de tests, puis commandes de serveur. */
const BASH_TESTS = /\bnpm (run )?test\b|\bnode --test\b|\bnpx (vitest|jest)\b/
const BASH_SERVER = /\bnpm (run )?start\b|\bnode server\b|\b(kill|pkill|killall)\b/

/** II.1 -- les quatre variables de telemetrie, ecrites dans la cle `env` de settings.json. */
export function telemetrySettingsEnv(endpoint: string): Record<string, string> {
  return {
    CLAUDE_CODE_ENABLE_TELEMETRY: '1',
    OTEL_LOGS_EXPORTER: 'otlp',
    OTEL_EXPORTER_OTLP_PROTOCOL: 'http/json',
    OTEL_EXPORTER_OTLP_ENDPOINT: endpoint,
  }
}

/* ══════════════════════════════════════ collecteur OTLP de la session ═══ */

export interface OtlpCollected {
  /** Corps recus sur /v1/logs, dans l'ordre de reception, tels que recus (JSON). */
  readonly logs: unknown[]
  readonly metrics: unknown[]
}

export interface OtlpCollector {
  readonly endpoint: string
  /** Attend la fin des envois en cours, puis ferme le collecteur. */
  close(): Promise<OtlpCollected>
}

function decodeBody(raw: Buffer, encoding: string | undefined): unknown {
  let buf = raw
  try {
    if (encoding === 'gzip') buf = zlib.gunzipSync(raw)
    else if (encoding === 'deflate') buf = zlib.inflateSync(raw)
  } catch {
    buf = raw
  }
  const text = buf.toString('utf8')
  try {
    return JSON.parse(text) as unknown
  } catch {
    return { corps_illisible: text }
  }
}

/** II.8 -- delai d'inactivite keep-alive du collecteur, bien au-dela de l'intervalle d'export. */
const COLLECTOR_KEEPALIVE_MS = 10 * 60_000

/** Collecteur OTLP HTTP/JSON sur la boucle locale, port ephemere (II.1). */
export function openOtlpCollector(): Promise<OtlpCollector> {
  const logs: unknown[] = []
  const metrics: unknown[] = []
  let inFlight = 0
  let lastActivity = Date.now()
  const server = http.createServer((req, res) => {
    inFlight += 1
    lastActivity = Date.now()
    const chunks: Buffer[] = []
    req.on('data', (c: Buffer) => chunks.push(c))
    req.on('error', () => {
      inFlight -= 1
    })
    req.on('end', () => {
      const route = (req.url ?? '').split('?')[0]
      const enc = req.headers['content-encoding']
      if (req.method === 'POST' && (route === '/v1/logs' || route === '/v1/metrics')) {
        const body = decodeBody(Buffer.concat(chunks), typeof enc === 'string' ? enc.toLowerCase() : undefined)
        if (route === '/v1/logs') logs.push(body)
        else metrics.push(body)
        res.writeHead(200, { 'content-type': 'application/json' })
        res.end('{}')
      } else {
        res.writeHead(404, { 'content-type': 'application/json' })
        res.end('{}')
      }
      lastActivity = Date.now()
      inFlight -= 1
    })
  })
  // II.8 -- la CLI exporte toutes les ~5 s sur une connexion keep-alive : le
  // delai d'inactivite par defaut de Node (5 s) fermait la socket au moment
  // ou l'exportateur la reutilisait (lot perdu, api_request_manquant). Le
  // collecteur vit le temps d'une session ; close() ferme ses connexions.
  server.keepAliveTimeout = COLLECTOR_KEEPALIVE_MS
  server.headersTimeout = COLLECTOR_KEEPALIVE_MS + 60_000
  return new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const port = (server.address() as AddressInfo).port
      resolve({
        endpoint: `http://127.0.0.1:${String(port)}`,
        close: async () => {
          // Les derniers envois de la CLI partent a sa sortie : on attend que
          // ceux en cours soient recus et que le collecteur soit au repos.
          const deadline = Date.now() + 5_000
          while (Date.now() < deadline && (inFlight > 0 || Date.now() - lastActivity < 150)) {
            await new Promise((r) => setTimeout(r, 25))
          }
          await new Promise<void>((r) => {
            server.close(() => r())
            server.closeAllConnections()
          })
          return { logs: [...logs], metrics: [...metrics] }
        },
      })
    })
  })
}

/** II.1 -- la cle `env` de `$CLAUDE_CONFIG_DIR/settings.json` recoit la
 *  telemetrie de la session ; les autres cles du fichier sont preservees. */
export function writeTelemetrySettings(claudeConfigDir: string, endpoint: string): void {
  const file = path.join(claudeConfigDir, 'settings.json')
  let settings: Record<string, unknown> = {}
  if (fs.existsSync(file)) {
    try {
      const v = JSON.parse(fs.readFileSync(file, 'utf8')) as unknown
      if (v !== null && typeof v === 'object' && !Array.isArray(v)) settings = v as Record<string, unknown>
    } catch {
      /* illisible : remplace par un objet neuf */
    }
  }
  settings['env'] = telemetrySettingsEnv(endpoint)
  fs.mkdirSync(claudeConfigDir, { recursive: true })
  fs.writeFileSync(file, `${JSON.stringify(settings, null, 2)}\n`)
}

/* ══════════════════════════════════════════════ lecture OTEL ═══════════ */

interface OtelEvent {
  readonly name: string
  readonly seq: number
  readonly order: number
  readonly attrs: Record<string, string | number | boolean | null>
}

function attrValue(v: unknown): string | number | boolean | null {
  if (v === null || typeof v !== 'object') return null
  const o = v as Record<string, unknown>
  if (typeof o['stringValue'] === 'string') return o['stringValue']
  if ('intValue' in o) {
    const n = typeof o['intValue'] === 'number' ? o['intValue'] : Number(o['intValue'])
    return Number.isFinite(n) ? n : null
  }
  if ('doubleValue' in o) {
    const n = Number(o['doubleValue'])
    return Number.isFinite(n) ? n : null
  }
  if (typeof o['boolValue'] === 'boolean') return o['boolValue']
  return null
}

const asArray = (v: unknown): unknown[] => (Array.isArray(v) ? v : [])
const asObject = (v: unknown): Record<string, unknown> =>
  v !== null && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {}

function otelEvents(bodies: readonly unknown[]): OtelEvent[] {
  const out: OtelEvent[] = []
  let order = 0
  for (const body of bodies) {
    for (const rl of asArray(asObject(body)['resourceLogs'])) {
      for (const sl of asArray(asObject(rl)['scopeLogs'])) {
        for (const rec of asArray(asObject(sl)['logRecords'])) {
          const r = asObject(rec)
          const attrs: Record<string, string | number | boolean | null> = {}
          for (const a of asArray(r['attributes'])) {
            const ao = asObject(a)
            if (typeof ao['key'] === 'string') attrs[ao['key']] = attrValue(ao['value'])
          }
          const bodyName = attrValue(r['body'])
          let name = typeof attrs['event.name'] === 'string' ? attrs['event.name'] : typeof bodyName === 'string' ? bodyName : ''
          if (name.startsWith('claude_code.')) name = name.slice('claude_code.'.length)
          const seq = intOrNull(attrs['event.sequence']) ?? Number.NaN
          out.push({ name, seq, order, attrs })
          order += 1
        }
      }
    }
  }
  // Ordre `event.sequence` quand il est present, sinon ordre de reception.
  return out.sort((a, b) => {
    if (Number.isFinite(a.seq) && Number.isFinite(b.seq) && a.seq !== b.seq) return a.seq - b.seq
    return a.order - b.order
  })
}

const str = (v: unknown): string | null => (typeof v === 'string' && v !== '' ? v : null)
/** II.2 -- un entier OTEL : nombre, ou chaine decimale (`intValue` protobuf-JSON, ou
 *  `stringValue` comme la CLI 2.1.323 en envoie dans `tool_result`). */
const intOrNull = (v: unknown): number | null => {
  if (typeof v === 'number') return Number.isFinite(v) ? Math.trunc(v) : null
  if (typeof v === 'string' && /^\s*-?\d+\s*$/.test(v)) {
    const n = Number(v)
    return Number.isFinite(n) ? Math.trunc(n) : null
  }
  return null
}
const int = (v: unknown): number => intOrNull(v) ?? 0

/* ════════════════════════════════════════════ lecture du flux ═══════════ */

interface StreamToolUse {
  readonly id: string
  readonly name: string
  readonly input: unknown
}

interface StreamMessage {
  readonly id: string
  /** `parent_tool_use_id` du flux : null pour l'agent principal. */
  readonly parent: string | null
  readonly usage: { input: number; cacheRead: number; cacheCreation: number }
  readonly tools: StreamToolUse[]
}

/** Bloc `tool_result` du flux (message `user`). */
interface StreamToolResult {
  readonly isError: boolean
  /** Contenu textuel du resultat (chaine, ou textes concatenes d'un tableau). */
  readonly content: string
}

interface ParsedStream {
  readonly sessionId: string | null
  readonly messages: StreamMessage[]
  /** Premier bloc `tool_result` du flux pour chaque `tool_use_id`. */
  readonly results: Map<string, StreamToolResult>
  readonly modelUsage: Record<string, unknown> | null
  /** SC-011 : `tools` de chaque evenement system/init du flux (sous-agents compris). */
  readonly initTools: string[][]
  /** II.9 : `cwd` du premier system/init (racine du depot du candidat). */
  readonly cwd: string | null
}

/** Le flux est-il un flux `stream-json` (une ligne `system/init`) ? */
export function isStreamJsonOutput(stdout: string): boolean {
  for (const line of stdout.split('\n')) {
    if (line.trim() === '') continue
    try {
      const v = asObject(JSON.parse(line) as unknown)
      if (v['type'] === 'system' && v['subtype'] === 'init') return true
    } catch {
      /* ligne illisible */
    }
  }
  return false
}

function parseStream(stdout: string): ParsedStream {
  let sessionId: string | null = null
  let modelUsage: Record<string, unknown> | null = null
  const messages: StreamMessage[] = []
  const byId = new Map<string, StreamMessage>()
  const results = new Map<string, StreamToolResult>()
  const initTools: string[][] = []
  let cwd: string | null = null
  for (const line of stdout.split('\n')) {
    if (line.trim() === '') continue
    let v: Record<string, unknown>
    try {
      v = asObject(JSON.parse(line) as unknown)
    } catch {
      continue
    }
    const type = v['type']
    if (type === 'system' && v['subtype'] === 'init') {
      if (sessionId === null) sessionId = str(v['session_id'])
      if (cwd === null) cwd = str(v['cwd'])
      initTools.push(asArray(v['tools']).map((t) => String(t)))
    } else if (type === 'result') {
      const mu = v['modelUsage']
      if (mu !== null && typeof mu === 'object' && !Array.isArray(mu)) modelUsage = mu as Record<string, unknown>
      if (sessionId === null) sessionId = str(v['session_id'])
    } else if (type === 'user') {
      for (const b of asArray(asObject(v['message'])['content'])) {
        const bo = asObject(b)
        if (bo['type'] !== 'tool_result') continue
        const tid = str(bo['tool_use_id'])
        if (tid === null || results.has(tid)) continue
        results.set(tid, { isError: bo['is_error'] === true, content: toolResultText(bo['content']) })
      }
    } else if (type === 'assistant') {
      const msg = asObject(v['message'])
      const id = str(msg['id'])
      if (id === null) continue
      let m = byId.get(id)
      if (m === undefined) {
        const u = asObject(msg['usage'])
        m = {
          id,
          parent: str(v['parent_tool_use_id']),
          usage: { input: int(u['input_tokens']), cacheRead: int(u['cache_read_input_tokens']), cacheCreation: int(u['cache_creation_input_tokens']) },
          tools: [],
        }
        byId.set(id, m)
        messages.push(m)
      }
      for (const b of asArray(msg['content'])) {
        const bo = asObject(b)
        if (bo['type'] !== 'tool_use') continue
        const tid = str(bo['id'])
        if (tid === null || m.tools.some((t) => t.id === tid)) continue
        m.tools.push({ id: tid, name: typeof bo['name'] === 'string' ? bo['name'] : '', input: bo['input'] ?? {} })
      }
    }
  }
  return { sessionId, messages, results, modelUsage, initTools, cwd }
}

function toolResultText(content: unknown): string {
  if (typeof content === 'string') return content
  return asArray(content)
    .map((c) => {
      const co = asObject(c)
      return typeof co['text'] === 'string' ? co['text'] : ''
    })
    .join('')
}

/** II.6 -- appel rejete par la CLI comme outil inexistant : son tool_result du
 *  flux est en erreur ET porte le message de la CLI. */
const isRejectedResult = (r: StreamToolResult | undefined): r is StreamToolResult =>
  r !== undefined && r.isError && r.content.includes(REJECTED_TOOL_MARK)

/** II.6 -- categorie d'un appel rejete : l'outil autorise de meme nom sans
 *  tenir compte de la casse (avec son input), sinon `texte`. */
export function rejectedToolCategory(name: string, input: unknown): TokenLedgerCategory {
  const lower = name.toLowerCase()
  for (const known of KNOWN_TOOLS) {
    if (known.toLowerCase() === lower) return toolCategory(known, input) ?? 'texte'
  }
  return 'texte'
}

/* ═══════════════════════════════════════════════ categories (II.3) ══════ */

export function toolCategory(name: string, input: unknown): TokenLedgerCategory | null {
  const i = asObject(input)
  switch (name) {
    case 'Read':
    case 'Grep':
    case 'Glob':
    case 'Edit':
    case 'Write':
      return name
    case 'Bash': {
      const cmd = typeof i['command'] === 'string' ? i['command'] : ''
      if (BASH_TESTS.test(cmd)) return 'Bash:tests'
      if (BASH_SERVER.test(cmd)) return 'Bash:serveur'
      return 'Bash:autre'
    }
    case 'Task':
      return i['subagent_type'] === 'Explore' ? 'Task:Explore' : 'Task:autre'
    default:
      return null
  }
}

/* ═══════════════════════════════════ genres de Bash:autre et cibles (II.9) ══ */

export const TOKEN_LEDGER_BASH_AUTRE_TABLE = 'bench_token_ledger_bash_autre'
export const TOKEN_LEDGER_TARGETS_TABLE = 'bench_token_ledger_targets'
export const TOKEN_LEDGER_BASH_GENRES = ['lecture', 'ecriture', 'git', 'autre'] as const
export type TokenLedgerBashGenre = (typeof TOKEN_LEDGER_BASH_GENRES)[number]
export const TOKEN_LEDGER_TARGETS = ['test', 'prod', 'docs', 'autre'] as const
export type TokenLedgerTarget = (typeof TOKEN_LEDGER_TARGETS)[number]
/** Portees de la repartition par cible : cinq categories d'outils de fichiers, deux genres Bash. */
export const TOKEN_LEDGER_TARGET_SCOPES = ['Read', 'Grep', 'Glob', 'Edit', 'Write', 'lecture', 'ecriture'] as const
export type TokenLedgerTargetScope = (typeof TOKEN_LEDGER_TARGET_SCOPES)[number]

const BASH_NEUTRAL_REDIRECTS = [/\d*>&\d+/g, /(?:&|\d)?>{1,2}\s*\/dev\/null\b/g]
const BASH_WRITE =
  /<<|\bpython3?\b|\bnode\s+-e\b|\bsed\s+(?:-[A-Za-z]+\s+)*-[A-Za-z]*i|\btee\b|>|\b(?:mv|cp|rm|mkdir|touch|chmod)\b|\bnpm\s+(?:i|install)\b|\bperl\s+-pi\b/
const BASH_GIT = /\bgit\s+(?:add|commit|stash|reset|checkout)\b/
const BASH_READ = /\b(?:cat|sed|head|tail|grep|rg|ls|find|wc|nl|awk|less|tree|diff|jq)\b|\bgit\s+(?:diff|log|show|status|grep)\b/

/** II.9 -- genre d'une commande `Bash:autre`. */
export function bashGenre(command: string): TokenLedgerBashGenre {
  let c = command
  for (const r of BASH_NEUTRAL_REDIRECTS) c = c.replace(r, ' ')
  if (BASH_WRITE.test(c)) return 'ecriture'
  if (BASH_GIT.test(c)) return 'git'
  if (BASH_READ.test(c)) return 'lecture'
  return 'autre'
}

const TEST_SEGMENTS = new Set(['test', 'tests', '__tests__', 'spec'])

/** II.9 -- cible d'un chemin, rendu relatif au depot du candidat (`cwd` de system/init). */
export function pathTarget(raw: string, cwd: string | null): TokenLedgerTarget {
  let p = raw.trim().replace(/^['"]+|['"]+$/g, '')
  if (cwd !== null && cwd !== '') {
    const root = cwd.replace(/\/+$/, '')
    if (p === root) p = ''
    else if (p.startsWith(`${root}/`)) p = p.slice(root.length + 1)
    else if (p.startsWith('/')) return 'autre'
  }
  const segments = p.split('/').filter((s) => s !== '' && s !== '.')
  const name = segments[segments.length - 1] ?? ''
  if (segments.some((s) => TEST_SEGMENTS.has(s)) || /\.(?:test|spec)\.[^./]+$/.test(name)) return 'test'
  if (segments[0] === 'docs' || /\.(?:md|ya?ml)$/i.test(name)) return 'docs'
  if (/\.(?:js|mjs|cjs|ts)$/.test(name) || (name.endsWith('.json') && name !== 'package-lock.json') || segments[0] === 'src' || segments[0] === 'lib') return 'prod'
  return 'autre'
}

/** II.9 -- cibles distinctes (test, prod, docs) des chemins nommes dans une commande ; aucune : autre. */
export function commandTargets(command: string, cwd: string | null): TokenLedgerTarget[] {
  const out: TokenLedgerTarget[] = []
  for (const tok of command.match(/[\w.\-/*~@+]+/g) ?? []) {
    if (tok.startsWith('-')) continue
    const t = pathTarget(tok, cwd)
    if (t !== 'autre' && !out.includes(t)) out.push(t)
  }
  return out.length > 0 ? out : ['autre']
}

/** II.9 -- genre (Bash:autre) et cibles d'un outil ; `name` est le nom de l'outil autorise. */
function toolExtras(
  name: string,
  category: TokenLedgerCategory,
  input: unknown,
  cwd: string | null,
): { genre: TokenLedgerBashGenre | null; targets: TokenLedgerTarget[] | null; scope: TokenLedgerTargetScope | null } {
  const i = asObject(input)
  const s = (k: string): string | null => (typeof i[k] === 'string' && i[k] !== '' ? (i[k] as string) : null)
  const one = (p: string | null): TokenLedgerTarget[] => [p === null ? 'autre' : pathTarget(p, cwd)]
  if (category === 'Bash:autre') {
    const command = s('command') ?? ''
    const genre = bashGenre(command)
    if (genre === 'lecture' || genre === 'ecriture') return { genre, targets: commandTargets(command, cwd), scope: genre }
    return { genre, targets: null, scope: null }
  }
  switch (name) {
    case 'Read':
    case 'Edit':
    case 'Write':
      return category === name ? { genre: null, targets: one(s('file_path')), scope: name } : { genre: null, targets: null, scope: null }
    case 'Grep':
      return category === 'Grep' ? { genre: null, targets: one(s('path')), scope: 'Grep' } : { genre: null, targets: null, scope: null }
    case 'Glob': {
      if (category !== 'Glob') return { genre: null, targets: null, scope: null }
      const dir = s('path')
      const pat = s('pattern')
      return { genre: null, targets: one(dir !== null && pat !== null ? `${dir.replace(/\/+$/, '')}/${pat}` : dir ?? pat), scope: 'Glob' }
    }
    default:
      return { genre: null, targets: null, scope: null }
  }
}

/** Nom de l'outil autorise de meme nom sans la casse (II.6), sinon le nom tel quel. */
const knownName = (name: string): string => [...KNOWN_TOOLS].find((k) => k.toLowerCase() === name.toLowerCase()) ?? name

const inputSizeBytes = (input: unknown): number => Buffer.byteLength(JSON.stringify(input ?? {}) ?? '', 'utf8')

/** II.4 -- N jetons sur des poids w_i : floor(N.w_i/W), puis un jeton de plus
 *  aux plus grands restes (N.w_i mod W), a egalite dans l'ordre d'apparition. */
export function apportion(n: number, weights: readonly number[]): number[] {
  const W = weights.reduce((a, w) => a + w, 0)
  if (W <= 0 || n <= 0) return weights.map(() => 0)
  const N = BigInt(n)
  const WB = BigInt(W)
  const parts = weights.map((w) => N * BigInt(w) / WB)
  const rests = weights.map((w, i) => ({ i, r: (N * BigInt(w)) % WB }))
  let left = n - parts.reduce((a, p) => a + Number(p), 0)
  rests.sort((a, b) => (a.r === b.r ? a.i - b.i : a.r > b.r ? -1 : 1))
  const out = parts.map(Number)
  for (const { i } of rests) {
    if (left <= 0) break
    out[i] = (out[i] ?? 0) + 1
    left -= 1
  }
  return out
}

/* ═════════════════════════════════════════════ construction (II.2-5) ════ */

export interface TokenLedgerCall {
  readonly rank: number
  readonly request_id: string
  readonly message_id: string | null
  readonly agent_id: string | null
  readonly parent_tool_use_id: string | null
  readonly model: string
  readonly input_tokens: number
  readonly output_tokens: number
  readonly cache_read_tokens: number
  readonly cache_creation_tokens: number
}

export interface TokenLedgerTool {
  readonly tool_use_id: string
  readonly request_id: string | null
  readonly tool_name: string
  readonly category: TokenLedgerCategory
  readonly input_size_bytes: number
  readonly result_size_bytes: number | null
  readonly duration_ms: number | null
  readonly success: boolean | null
  /** II.6 -- true pour un appel rejete par la CLI comme outil inexistant. */
  readonly rejected: boolean
  /** II.9 -- genre d'un `Bash:autre`, null sinon. */
  readonly bash_genre: TokenLedgerBashGenre | null
  /** II.9 -- cibles d'un outil de lecture ou d'ecriture (ordre de premiere apparition), null sinon. */
  readonly targets: TokenLedgerTarget[] | null
}

export interface TokenLedgerCost {
  readonly category: TokenLedgerCategory
  readonly input_tokens: number
  readonly direct_output_tokens: number
  readonly direct_cache_creation_tokens: number
  readonly persistence_cache_read_tokens: number
}

/** II.9 -- cout de `Bash:autre` d'un genre (memes composantes que TokenLedgerCost). */
export interface TokenLedgerBashAutreCost {
  readonly genre: TokenLedgerBashGenre
  readonly input_tokens: number
  readonly direct_output_tokens: number
  readonly direct_cache_creation_tokens: number
  readonly persistence_cache_read_tokens: number
}

/** II.9 -- cout d'une portee (categorie de fichiers ou genre Bash) sur une cible. */
export interface TokenLedgerTargetCost {
  readonly scope: TokenLedgerTargetScope
  readonly target: TokenLedgerTarget
  readonly input_tokens: number
  readonly direct_output_tokens: number
  readonly direct_cache_creation_tokens: number
  readonly persistence_cache_read_tokens: number
}

export interface TokenLedger {
  readonly sessionId: string
  readonly status: TokenLedgerStatus
  /** Detail lisible de l'echec (vide si reconcilie). */
  readonly detail: string
  readonly calls: TokenLedgerCall[]
  readonly tools: TokenLedgerTool[]
  readonly costs: TokenLedgerCost[]
  /** II.9 -- `Bash:autre` reparti en quatre genres (somme exacte). */
  readonly bashAutre: TokenLedgerBashAutreCost[]
  /** II.9 -- sept portees x quatre cibles (somme exacte par portee). */
  readonly targets: TokenLedgerTargetCost[]
}

interface ApiRequest {
  readonly requestId: string
  readonly agentId: string | null
  readonly model: string
  readonly input: number
  readonly output: number
  readonly cacheRead: number
  readonly cacheCreation: number
}

const MAIN = '\u0000principal'
const agentKey = (agentId: string | null): string => agentId ?? MAIN

export function buildTokenLedger(stdout: string, otlpLogs: readonly unknown[]): TokenLedger {
  const stream = parseStream(stdout)
  const sessionId = stream.sessionId ?? ''
  const events = otelEvents(otlpLogs)
  const fail = (status: TokenLedgerFailureCode, detail: string): TokenLedger => ({ sessionId, status, detail, calls: [], tools: [], costs: [], bashAutre: [], targets: [] })

  // ── SC-011 : l'init n'expose que les outils autorises (l'exposition seule
  //    change le contexte, donc le cout, meme sans appel) ──
  const exposed = [...new Set(stream.initTools.flat().filter((t) => !KNOWN_TOOLS.has(t)))]
  if (exposed.length > 0) {
    return fail('outils_exposes', `system/init expose ${String(exposed.length)} outil(s) hors ${[...KNOWN_TOOLS].join(', ')} : ${exposed.slice(0, 8).join(', ')}`)
  }

  // ── api_request, dans l'ordre `event.sequence` (rang, sous-agents compris) ──
  const apiRequests: ApiRequest[] = []
  for (const e of events) {
    if (e.name !== 'api_request') continue
    const requestId = str(e.attrs['request_id'])
    if (requestId === null) continue
    apiRequests.push({
      requestId,
      agentId: str(e.attrs['agent_id']),
      model: typeof e.attrs['model'] === 'string' ? e.attrs['model'] : '',
      input: int(e.attrs['input_tokens']),
      output: int(e.attrs['output_tokens']),
      cacheRead: int(e.attrs['cache_read_tokens']),
      cacheCreation: int(e.attrs['cache_creation_tokens']),
    })
  }
  const apiByRequest = new Map(apiRequests.map((a) => [a.requestId, a]))

  // ── outils vus par OTEL : appel emetteur (request_id), resultat ──
  const toolRequest = new Map<string, string>()
  const toolResult = new Map<string, { size: number | null; duration: number | null; success: boolean | null; requestId: string | null }>()
  for (const e of events) {
    if (e.name !== 'tool_decision' && e.name !== 'tool_result') continue
    const tid = str(e.attrs['tool_use_id'])
    if (tid === null) continue
    const rid = str(e.attrs['request_id'])
    if (rid !== null && !toolRequest.has(tid)) toolRequest.set(tid, rid)
    if (e.name === 'tool_result') {
      const s = e.attrs['success']
      toolResult.set(tid, {
        size: intOrNull(e.attrs['tool_result_size_bytes']),
        duration: intOrNull(e.attrs['duration_ms']),
        success: typeof s === 'boolean' ? s : s === 'true' ? true : s === 'false' ? false : null,
        requestId: rid,
      })
    }
  }

  // ── agents : `parent_tool_use_id` du flux <-> `agent_id` OTEL ──
  const parentToAgent = new Map<string, string>()
  for (const m of stream.messages) {
    if (m.parent === null || parentToAgent.has(m.parent)) continue
    for (const t of m.tools) {
      const rid = toolRequest.get(t.id)
      const a = rid === undefined ? undefined : apiByRequest.get(rid)
      if (a !== undefined && a.agentId !== null) {
        parentToAgent.set(m.parent, a.agentId)
        break
      }
    }
  }
  {
    // Repli : ordre de premiere apparition, pour les agents sans outil.
    const parents: string[] = []
    for (const m of stream.messages) if (m.parent !== null && !parents.includes(m.parent)) parents.push(m.parent)
    const agents: string[] = []
    for (const a of apiRequests) if (a.agentId !== null && !agents.includes(a.agentId)) agents.push(a.agentId)
    const usedAgents = new Set(parentToAgent.values())
    const freeAgents = agents.filter((a) => !usedAgents.has(a))
    for (const p of parents) {
      if (parentToAgent.has(p)) continue
      const a = freeAgents.shift()
      if (a !== undefined) parentToAgent.set(p, a)
    }
  }

  // ── appariement : par agent, k-ieme message.id <-> k-ieme api_request concordant ──
  const apisByAgent = new Map<string, ApiRequest[]>()
  for (const a of apiRequests) {
    const k = agentKey(a.agentId)
    const l = apisByAgent.get(k) ?? []
    l.push(a)
    apisByAgent.set(k, l)
  }
  const cursor = new Map<string, number>()
  const messageOfRequest = new Map<string, StreamMessage>()
  const requestOfMessage = new Map<string, ApiRequest>()
  const missing: string[] = []
  for (const m of stream.messages) {
    const agentId = m.parent === null ? null : parentToAgent.get(m.parent) ?? null
    if (m.parent !== null && agentId === null) {
      missing.push(m.id)
      continue
    }
    const k = agentKey(agentId)
    const list = apisByAgent.get(k) ?? []
    let i = cursor.get(k) ?? 0
    let found: ApiRequest | undefined
    for (; i < list.length; i += 1) {
      const a = list[i] as ApiRequest
      if (a.input === m.usage.input && a.cacheRead === m.usage.cacheRead && a.cacheCreation === m.usage.cacheCreation) {
        found = a
        i += 1
        break
      }
    }
    if (found === undefined) {
      missing.push(m.id)
      continue
    }
    cursor.set(k, i)
    messageOfRequest.set(found.requestId, m)
    requestOfMessage.set(m.id, found)
  }
  if (missing.length > 0) {
    return fail('api_request_manquant', `message.id sans api_request : ${missing.slice(0, 5).join(', ')}`)
  }

  // ── outils (un par tool_use du flux) ──
  const unknown: string[] = []
  const tools: (TokenLedgerTool & { agent: string; inputSize: number; scope: TokenLedgerTargetScope | null })[] = []
  /** II.6 -- appels rejetes, par request_id de leur appel emetteur (ordre du flux). */
  const rejectedOfRequest = new Map<string, (typeof tools)[number][]>()
  for (const m of stream.messages) {
    const emitter = requestOfMessage.get(m.id)
    for (const t of m.tools) {
      const streamResult = stream.results.get(t.id)
      if (isRejectedResult(streamResult) && emitter !== undefined) {
        const inputSize = inputSizeBytes(t.input)
        const category = rejectedToolCategory(t.name, t.input)
        const extras = toolExtras(knownName(t.name), category, t.input, stream.cwd)
        const row = {
          tool_use_id: t.id,
          request_id: emitter.requestId,
          tool_name: t.name,
          category,
          input_size_bytes: inputSize,
          result_size_bytes: Buffer.byteLength(streamResult.content, 'utf8'),
          duration_ms: null,
          success: false,
          rejected: true,
          bash_genre: extras.genre,
          targets: extras.targets,
          agent: agentKey(emitter.agentId),
          inputSize,
          scope: extras.scope,
        }
        tools.push(row)
        const l = rejectedOfRequest.get(emitter.requestId) ?? []
        l.push(row)
        rejectedOfRequest.set(emitter.requestId, l)
        continue
      }
      const category = toolCategory(t.name, t.input)
      if (category === null) {
        unknown.push(`${t.name} (${t.id})`)
        continue
      }
      const requestId = toolRequest.get(t.id) ?? emitter?.requestId ?? null
      const res = toolResult.get(t.id)
      const owner = requestId === null ? undefined : apiByRequest.get(requestId)
      const inputSize = inputSizeBytes(t.input)
      const extras = toolExtras(t.name, category, t.input, stream.cwd)
      tools.push({
        tool_use_id: t.id,
        request_id: requestId,
        tool_name: t.name,
        category,
        input_size_bytes: inputSize,
        result_size_bytes: res?.size ?? null,
        duration_ms: res?.duration ?? null,
        success: res?.success ?? null,
        rejected: false,
        bash_genre: extras.genre,
        targets: extras.targets,
        agent: agentKey(owner?.agentId ?? emitter?.agentId ?? null),
        inputSize,
        scope: extras.scope,
      })
    }
  }
  if (unknown.length > 0) return fail('outil_inconnu', `outil(s) hors ${[...KNOWN_TOOLS].join(', ')} : ${unknown.slice(0, 5).join(', ')}`)

  // ── reconciliation avec modelUsage (par modele, quatre comptes) ──
  const sums = new Map<string, [number, number, number, number]>()
  for (const a of apiRequests) {
    const s = sums.get(a.model) ?? [0, 0, 0, 0]
    s[0] += a.input
    s[1] += a.output
    s[2] += a.cacheRead
    s[3] += a.cacheCreation
    sums.set(a.model, s)
  }
  const mu = stream.modelUsage ?? {}
  const ecarts: string[] = []
  for (const model of new Set([...sums.keys(), ...Object.keys(mu)])) {
    const s = sums.get(model) ?? [0, 0, 0, 0]
    const u = asObject(mu[model])
    const expected: [string, number][] = [
      ['inputTokens', int(u['inputTokens'])],
      ['outputTokens', int(u['outputTokens'])],
      ['cacheReadInputTokens', int(u['cacheReadInputTokens'])],
      ['cacheCreationInputTokens', int(u['cacheCreationInputTokens'])],
    ]
    expected.forEach(([k, v], i) => {
      if (s[i] !== v) ecarts.push(`${model} ${k} : api_request ${String(s[i])} != modelUsage ${String(v)}`)
    })
  }
  if (stream.modelUsage === null) ecarts.push('aucun modelUsage dans le flux')
  if (ecarts.length > 0) return fail('somme_differente_de_model_usage', ecarts.slice(0, 5).join(' ; '))

  // ── lignes du grand livre ──
  const calls: TokenLedgerCall[] = apiRequests.map((a, i) => {
    const m = messageOfRequest.get(a.requestId)
    return {
      rank: i + 1,
      request_id: a.requestId,
      message_id: m?.id ?? null,
      agent_id: a.agentId,
      parent_tool_use_id: m?.parent ?? null,
      model: a.model,
      input_tokens: a.input,
      output_tokens: a.output,
      cache_read_tokens: a.cacheRead,
      cache_creation_tokens: a.cacheCreation,
    }
  })

  // ── ventilation (II.4), dans l'ordre chronologique des evenements OTEL ──
  const cost = new Map<TokenLedgerCategory, { i: number; o: number; w: number; r: number }>()
  for (const c of TOKEN_LEDGER_CATEGORIES) cost.set(c, { i: 0, o: 0, w: 0, r: 0 })
  /** II.9 -- parts recues par chaque outil (par tool_use_id), dans sa categorie. */
  const perTool = new Map<string, { i: number; o: number; w: number; r: number }>()
  const add = (c: TokenLedgerCategory, k: 'i' | 'o' | 'w' | 'r', n: number, tool: string | null = null): void => {
    const e = cost.get(c) as { i: number; o: number; w: number; r: number }
    e[k] += n
    if (tool === null) return
    const t = perTool.get(tool) ?? { i: 0, o: 0, w: 0, r: 0 }
    t[k] += n
    perTool.set(tool, t)
  }
  const toolById = new Map(tools.map((t) => [t.tool_use_id, t]))
  const toolsOfRequest = new Map<string, typeof tools>()
  for (const t of tools) {
    if (t.request_id === null) continue
    const l = toolsOfRequest.get(t.request_id) ?? []
    l.push(t)
    toolsOfRequest.set(t.request_id, l)
  }
  /** Resultats recus par chaque agent depuis son dernier appel. */
  const pending = new Map<string, { category: TokenLedgerCategory; size: number; tool: string }[]>()
  /** Resultats ecrits (presents dans le contexte), avec leur taille en jetons t(r). */
  const written = new Map<string, { category: TokenLedgerCategory; tokens: number; tool: string }[]>()
  const seenResults = new Set<string>()
  for (const e of events) {
    if (e.name === 'tool_result') {
      const tid = str(e.attrs['tool_use_id'])
      if (tid === null || seenResults.has(tid)) continue
      const t = toolById.get(tid)
      // Un appel rejete (II.6) est recu par le flux, jamais par un evenement OTEL.
      if (t === undefined || t.rejected) continue
      seenResults.add(tid)
      const l = pending.get(t.agent) ?? []
      l.push({ category: t.category, size: t.result_size_bytes ?? 0, tool: t.tool_use_id })
      pending.set(t.agent, l)
      continue
    }
    if (e.name !== 'api_request') continue
    const rid = str(e.attrs['request_id'])
    const a = rid === null ? undefined : apiByRequest.get(rid)
    if (a === undefined) continue
    const k = agentKey(a.agentId)
    // Entree non cachee : texte.
    add('texte', 'i', a.input)
    // Sortie : entre les outils de l'appel, au prorata de la taille de leurs appels.
    const own = toolsOfRequest.get(a.requestId) ?? []
    if (own.length === 0) add('texte', 'o', a.output)
    else
      apportion(a.output, own.map((t) => t.inputSize)).forEach((n, i) => {
        const t = own[i] as (typeof own)[number]
        add(t.category, 'o', n, t.tool_use_id)
      })
    // Cache lu : entre les resultats encore presents (ecrits par un appel anterieur) et texte.
    const present = written.get(k) ?? []
    const S = present.reduce((s, r) => s + r.tokens, 0)
    const T = Math.max(a.cacheRead, S)
    const readParts = apportion(a.cacheRead, [...present.map((r) => r.tokens), T - S])
    present.forEach((r, i) => add(r.category, 'r', readParts[i] ?? 0, r.tool))
    add('texte', 'r', readParts[present.length] ?? (present.length === 0 ? a.cacheRead : 0))
    // Cache ecrit : entre les resultats recus depuis l'appel precedent de l'agent.
    const received = pending.get(k) ?? []
    pending.set(k, [])
    if (received.length === 0 || received.every((r) => r.size === 0)) {
      add('texte', 'w', a.cacheCreation)
      for (const r of received) present.push({ category: r.category, tokens: 0, tool: r.tool })
    } else {
      const parts = apportion(a.cacheCreation, received.map((r) => r.size))
      received.forEach((r, i) => {
        const n = parts[i] ?? 0
        add(r.category, 'w', n, r.tool)
        present.push({ category: r.category, tokens: n, tool: r.tool })
      })
    }
    written.set(k, present)
    // II.6 : les resultats des appels rejetes emis par cet appel sont recus par
    // son agent (a la place de leur tool_result du flux) avant son appel suivant.
    for (const t of rejectedOfRequest.get(a.requestId) ?? []) {
      const l = pending.get(t.agent) ?? []
      l.push({ category: t.category, size: t.result_size_bytes ?? 0, tool: t.tool_use_id })
      pending.set(t.agent, l)
    }
  }
  const costs: TokenLedgerCost[] = TOKEN_LEDGER_CATEGORIES.map((c) => {
    const e = cost.get(c) as { i: number; o: number; w: number; r: number }
    return { category: c, input_tokens: e.i, direct_output_tokens: e.o, direct_cache_creation_tokens: e.w, persistence_cache_read_tokens: e.r }
  })

  // ── II.9 : Bash:autre par genre, portees par cible, depuis les parts de chaque outil ──
  type Quad = { i: number; o: number; w: number; r: number }
  const zero = (): Quad => ({ i: 0, o: 0, w: 0, r: 0 })
  const byGenre = new Map<TokenLedgerBashGenre, Quad>(TOKEN_LEDGER_BASH_GENRES.map((g) => [g, zero()]))
  const byTarget = new Map<string, Quad>()
  for (const sc of TOKEN_LEDGER_TARGET_SCOPES) for (const tg of TOKEN_LEDGER_TARGETS) byTarget.set(`${sc}|${tg}`, zero())
  for (const t of tools) {
    const q = perTool.get(t.tool_use_id) ?? zero()
    if (t.category === 'Bash:autre' && t.bash_genre !== null) {
      const g = byGenre.get(t.bash_genre) as Quad
      g.i += q.i
      g.o += q.o
      g.w += q.w
      g.r += q.r
    }
    const scope = t.scope
    const tgs = t.targets
    if (scope === null || tgs === null || tgs.length === 0) continue
    const ones = tgs.map(() => 1)
    for (const k of ['i', 'o', 'w', 'r'] as const) {
      apportion(q[k], ones).forEach((n, j) => {
        const e = byTarget.get(`${scope}|${tgs[j] as string}`) as Quad
        e[k] += n
      })
    }
  }
  const bashAutre: TokenLedgerBashAutreCost[] = TOKEN_LEDGER_BASH_GENRES.map((g) => {
    const e = byGenre.get(g) as Quad
    return { genre: g, input_tokens: e.i, direct_output_tokens: e.o, direct_cache_creation_tokens: e.w, persistence_cache_read_tokens: e.r }
  })
  const targets: TokenLedgerTargetCost[] = []
  for (const sc of TOKEN_LEDGER_TARGET_SCOPES) {
    for (const tg of TOKEN_LEDGER_TARGETS) {
      const e = byTarget.get(`${sc}|${tg}`) as Quad
      targets.push({ scope: sc, target: tg, input_tokens: e.i, direct_output_tokens: e.o, direct_cache_creation_tokens: e.w, persistence_cache_read_tokens: e.r })
    }
  }

  // Garde : la ventilation epuise exactement les quatre comptes de modelUsage.
  type Four = [number, number, number, number]
  const tot = costs.reduce<Four>(
    (s, c) => [s[0] + c.input_tokens, s[1] + c.direct_output_tokens, s[2] + c.persistence_cache_read_tokens, s[3] + c.direct_cache_creation_tokens],
    [0, 0, 0, 0],
  )
  const all = [...sums.values()].reduce<Four>((s, v) => [s[0] + v[0], s[1] + v[1], s[2] + v[2], s[3] + v[3]], [0, 0, 0, 0])
  if (tot.some((v, i) => v !== all[i])) {
    return fail('somme_differente_de_model_usage', `ventilation ${JSON.stringify(tot)} != modelUsage ${JSON.stringify(all)}`)
  }
  // Garde II.9 : genres = Bash:autre ; cibles d'une portee = sa categorie ou son genre.
  type LedgerFour = { input_tokens: number; direct_output_tokens: number; direct_cache_creation_tokens: number; persistence_cache_read_tokens: number }
  const four = (c: LedgerFour): string =>
    `${String(c.input_tokens)}/${String(c.direct_output_tokens)}/${String(c.direct_cache_creation_tokens)}/${String(c.persistence_cache_read_tokens)}`
  const sumOf = (rows: readonly LedgerFour[]): string =>
    four(
      rows.reduce<LedgerFour>(
        (s, c) => ({
          input_tokens: s.input_tokens + c.input_tokens,
          direct_output_tokens: s.direct_output_tokens + c.direct_output_tokens,
          direct_cache_creation_tokens: s.direct_cache_creation_tokens + c.direct_cache_creation_tokens,
          persistence_cache_read_tokens: s.persistence_cache_read_tokens + c.persistence_cache_read_tokens,
        }),
        { input_tokens: 0, direct_output_tokens: 0, direct_cache_creation_tokens: 0, persistence_cache_read_tokens: 0 },
      ),
    )
  const costOf = (c: string): LedgerFour => costs.find((x) => x.category === c) as LedgerFour
  const ecartsII9: string[] = []
  if (sumOf(bashAutre) !== four(costOf('Bash:autre'))) ecartsII9.push(`genres ${sumOf(bashAutre)} != Bash:autre ${four(costOf('Bash:autre'))}`)
  for (const sc of TOKEN_LEDGER_TARGET_SCOPES) {
    const ref = sc === 'lecture' || sc === 'ecriture' ? four(bashAutre.find((g) => g.genre === sc) as LedgerFour) : four(costOf(sc))
    const got = sumOf(targets.filter((t) => t.scope === sc))
    if (got !== ref) ecartsII9.push(`cibles ${sc} ${got} != ${ref}`)
  }
  if (ecartsII9.length > 0) return fail('somme_differente_de_model_usage', `repartition II.9 : ${ecartsII9.slice(0, 5).join(' ; ')}`)

  return {
    sessionId,
    status: TOKEN_LEDGER_STATUS_RECONCILED,
    detail: '',
    calls,
    tools: tools.map(({ agent: _a, inputSize: _s, scope: _c, ...t }) => t),
    costs,
    bashAutre,
    targets,
  }
}

/* ══════════════════════════════════════════════ persistance ═════════════ */

function socketDir(): string {
  const h = process.env['PGHOST']
  if (h !== undefined && h.startsWith('/') && fs.existsSync(h)) return h
  return '/var/run/postgresql'
}

function dsnFor(db: string): string {
  const user = process.env['PGUSER'] ?? os.userInfo().username
  return `postgresql://${encodeURIComponent(user)}@/${encodeURIComponent(db)}?host=${encodeURIComponent(socketDir())}`
}

/** SQL par l'entree standard (le flux brut d'une session depasse la taille d'un argument). */
function runPsqlScript(db: string, sql: string): void {
  try {
    execFileSync('psql', ['-tAqX', '-v', 'ON_ERROR_STOP=1', '-d', dsnFor(db), '-f', '-'], {
      input: sql,
      encoding: 'utf8',
      maxBuffer: PSQL_MAX_BUFFER,
      timeout: 120_000,
      stdio: ['pipe', 'pipe', 'pipe'],
    })
  } catch (e) {
    const err = e as { stdout?: string; stderr?: string; message?: string }
    throw new Error(`token-ledger.psql(${db}) a échoué : ${(err.stdout ?? '') + (err.stderr ?? '') + (err.message ?? '')}`.slice(0, 800))
  }
}

const lit = (s: string | null): string => (s === null ? 'NULL' : `'${s.replace(/'/g, "''")}'`)
const num = (n: number | null): string => (n === null ? 'NULL' : String(Math.trunc(n)))

const SCHEMA_SQL = `
CREATE TABLE IF NOT EXISTS ${TOKEN_LEDGER_SESSIONS_TABLE} (
  session_id text NOT NULL,
  campaign_id text,
  status text NOT NULL,
  detail text NOT NULL DEFAULT '',
  raw_stream text NOT NULL,
  raw_otel jsonb NOT NULL,
  raw_otel_metrics jsonb NOT NULL DEFAULT '[]'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ${TOKEN_LEDGER_TABLE} (
  session_id text NOT NULL,
  rank integer NOT NULL,
  request_id text NOT NULL,
  message_id text,
  agent_id text,
  parent_tool_use_id text,
  model text NOT NULL,
  input_tokens bigint NOT NULL,
  output_tokens bigint NOT NULL,
  cache_read_tokens bigint NOT NULL,
  cache_creation_tokens bigint NOT NULL,
  PRIMARY KEY (session_id, rank)
);
CREATE TABLE IF NOT EXISTS ${TOKEN_LEDGER_TOOLS_TABLE} (
  session_id text NOT NULL,
  tool_use_id text NOT NULL,
  request_id text,
  tool_name text NOT NULL,
  category text NOT NULL,
  input_size_bytes bigint NOT NULL,
  result_size_bytes bigint,
  duration_ms bigint,
  success boolean,
  rejected boolean NOT NULL DEFAULT false,
  PRIMARY KEY (session_id, tool_use_id)
);
ALTER TABLE ${TOKEN_LEDGER_TOOLS_TABLE} ADD COLUMN IF NOT EXISTS rejected boolean NOT NULL DEFAULT false;
ALTER TABLE ${TOKEN_LEDGER_TOOLS_TABLE} ADD COLUMN IF NOT EXISTS bash_genre text;
ALTER TABLE ${TOKEN_LEDGER_TOOLS_TABLE} ADD COLUMN IF NOT EXISTS targets text[];
CREATE TABLE IF NOT EXISTS ${TOKEN_LEDGER_COSTS_TABLE} (
  session_id text NOT NULL,
  category text NOT NULL,
  input_tokens bigint NOT NULL,
  direct_output_tokens bigint NOT NULL,
  direct_cache_creation_tokens bigint NOT NULL,
  persistence_cache_read_tokens bigint NOT NULL,
  PRIMARY KEY (session_id, category)
);
CREATE TABLE IF NOT EXISTS ${TOKEN_LEDGER_BASH_AUTRE_TABLE} (
  session_id text NOT NULL,
  genre text NOT NULL,
  input_tokens bigint NOT NULL,
  direct_output_tokens bigint NOT NULL,
  direct_cache_creation_tokens bigint NOT NULL,
  persistence_cache_read_tokens bigint NOT NULL,
  PRIMARY KEY (session_id, genre)
);
CREATE TABLE IF NOT EXISTS ${TOKEN_LEDGER_TARGETS_TABLE} (
  session_id text NOT NULL,
  scope text NOT NULL,
  target text NOT NULL,
  input_tokens bigint NOT NULL,
  direct_output_tokens bigint NOT NULL,
  direct_cache_creation_tokens bigint NOT NULL,
  persistence_cache_read_tokens bigint NOT NULL,
  PRIMARY KEY (session_id, scope, target)
);
`

export function ensureTokenLedgerTables(db: string): void {
  runPsqlScript(db, SCHEMA_SQL)
}

/** Persiste la session (donnees brutes toujours) et, si elle est reconciliee
 *  seulement, ses lignes d'appels, d'outils et de couts -- en une transaction. */
export function persistTokenLedger(
  db: string,
  input: { readonly campaignId: string; readonly ledger: TokenLedger; readonly rawStream: string; readonly otel: OtlpCollected },
): void {
  const { ledger } = input
  const sid = ledger.sessionId
  const parts: string[] = [SCHEMA_SQL, 'BEGIN;']
  parts.push(
    `INSERT INTO ${TOKEN_LEDGER_SESSIONS_TABLE}(session_id, campaign_id, status, detail, raw_stream, raw_otel, raw_otel_metrics) VALUES (` +
      `${lit(sid)}, ${lit(input.campaignId)}, ${lit(ledger.status)}, ${lit(ledger.detail)}, ${lit(input.rawStream)}, ` +
      `${lit(JSON.stringify(input.otel.logs))}::jsonb, ${lit(JSON.stringify(input.otel.metrics))}::jsonb);`,
  )
  parts.push(...ledgerRowsSql(sid, ledger))
  parts.push('COMMIT;')
  runPsqlScript(db, parts.join('\n'))
}

const textArray = (xs: readonly string[] | null): string => (xs === null ? 'NULL' : `ARRAY[${xs.map((x) => lit(x)).join(', ')}]::text[]`)

/** Lignes d'appels, d'outils, de couts, de genres et de cibles d'une session (rien si en echec). */
function ledgerRowsSql(sid: string, ledger: TokenLedger): string[] {
  const parts: string[] = []
  if (ledger.status !== TOKEN_LEDGER_STATUS_RECONCILED) return parts
  for (const c of ledger.calls) {
    parts.push(
      `INSERT INTO ${TOKEN_LEDGER_TABLE}(session_id, rank, request_id, message_id, agent_id, parent_tool_use_id, model, input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens) ` +
        `VALUES (${lit(sid)}, ${num(c.rank)}, ${lit(c.request_id)}, ${lit(c.message_id)}, ${lit(c.agent_id)}, ` +
        `${lit(c.parent_tool_use_id)}, ${lit(c.model)}, ${num(c.input_tokens)}, ${num(c.output_tokens)}, ${num(c.cache_read_tokens)}, ${num(c.cache_creation_tokens)});`,
    )
  }
  for (const t of ledger.tools) {
    parts.push(
      `INSERT INTO ${TOKEN_LEDGER_TOOLS_TABLE}(session_id, tool_use_id, request_id, tool_name, category, input_size_bytes, result_size_bytes, duration_ms, success, rejected, bash_genre, targets) ` +
        `VALUES (${lit(sid)}, ${lit(t.tool_use_id)}, ${lit(t.request_id)}, ${lit(t.tool_name)}, ${lit(t.category)}, ` +
        `${num(t.input_size_bytes)}, ${num(t.result_size_bytes)}, ${num(t.duration_ms)}, ${t.success === null ? 'NULL' : t.success ? 'true' : 'false'}, ${t.rejected ? 'true' : 'false'}, ` +
        `${lit(t.bash_genre)}, ${textArray(t.targets)});`,
    )
  }
  const four = (c: { input_tokens: number; direct_output_tokens: number; direct_cache_creation_tokens: number; persistence_cache_read_tokens: number }): string =>
    `${num(c.input_tokens)}, ${num(c.direct_output_tokens)}, ${num(c.direct_cache_creation_tokens)}, ${num(c.persistence_cache_read_tokens)}`
  const cols = 'input_tokens, direct_output_tokens, direct_cache_creation_tokens, persistence_cache_read_tokens'
  for (const c of ledger.costs) parts.push(`INSERT INTO ${TOKEN_LEDGER_COSTS_TABLE}(session_id, category, ${cols}) VALUES (${lit(sid)}, ${lit(c.category)}, ${four(c)});`)
  for (const g of ledger.bashAutre) parts.push(`INSERT INTO ${TOKEN_LEDGER_BASH_AUTRE_TABLE}(session_id, genre, ${cols}) VALUES (${lit(sid)}, ${lit(g.genre)}, ${four(g)});`)
  for (const t of ledger.targets) {
    parts.push(`INSERT INTO ${TOKEN_LEDGER_TARGETS_TABLE}(session_id, scope, target, ${cols}) VALUES (${lit(sid)}, ${lit(t.scope)}, ${lit(t.target)}, ${four(t)});`)
  }
  return parts
}

/* ══════════════════════════════════════════════ reconstruction (II.10) ══ */

export const TOKEN_LEDGER_REBUILD_RESULT_SCHEMA = 'bench.token_ledger_rebuild.result/1'

function runPsqlQuery(db: string, sql: string): string {
  try {
    return execFileSync('psql', ['-tAqX', '-v', 'ON_ERROR_STOP=1', '-d', dsnFor(db), '-f', '-'], {
      input: sql,
      encoding: 'utf8',
      maxBuffer: PSQL_MAX_BUFFER,
      timeout: 120_000,
      stdio: ['pipe', 'pipe', 'pipe'],
    })
  } catch (e) {
    const err = e as { stdout?: string; stderr?: string; message?: string }
    throw new Error(`token-ledger.psql(${db}) a échoué : ${(err.stdout ?? '') + (err.stderr ?? '') + (err.message ?? '')}`.slice(0, 800))
  }
}

export interface TokenLedgerRebuildInput {
  readonly postgresDatabase: string
  readonly campaignId: string
}

/**
 * II.10 -- `bench token-ledger-rebuild` : pour chaque session de
 * `bench_token_ledger_sessions` dont `campaign_id` commence par `<id>--`,
 * recalcule le grand livre (fonction pure `buildTokenLedger`) depuis
 * `raw_stream` et `raw_otel` persistes, et remplace en une transaction par
 * session son statut et ses lignes dans toutes les tables du grand livre.
 * Les donnees brutes ne sont jamais reecrites. Idempotente.
 */
export function rebuildTokenLedgers(input: TokenLedgerRebuildInput): Record<string, unknown> {
  const db = input.postgresDatabase
  runPsqlScript(db, SCHEMA_SQL)
  const prefix = `${input.campaignId}--`
  const ids = runPsqlQuery(
    db,
    `SELECT row_to_json(x) FROM (SELECT session_id, MIN(campaign_id) AS campaign_id, MIN(created_at) AS t
       FROM ${TOKEN_LEDGER_SESSIONS_TABLE}
      WHERE left(campaign_id, ${String(prefix.length)}) = ${lit(prefix)}
      GROUP BY session_id ORDER BY t, session_id) x;`,
  )
    .split('\n')
    .filter((l) => l.trim() !== '')
    .map((l) => JSON.parse(l) as { session_id: string; campaign_id: string })
  const sessions: { session_id: string; campaign_id: string; status: TokenLedgerStatus; detail: string }[] = []
  for (const { session_id: sid, campaign_id: campaignId } of ids) {
    const raw = runPsqlQuery(
      db,
      `SELECT row_to_json(x) FROM (SELECT raw_stream, raw_otel FROM ${TOKEN_LEDGER_SESSIONS_TABLE}
        WHERE session_id = ${lit(sid)} ORDER BY created_at LIMIT 1) x;`,
    ).trim()
    const row = JSON.parse(raw) as { raw_stream: string; raw_otel: unknown }
    const built = buildTokenLedger(row.raw_stream, Array.isArray(row.raw_otel) ? row.raw_otel : [])
    const ledger: TokenLedger = { ...built, sessionId: sid }
    const parts: string[] = ['BEGIN;']
    parts.push(`UPDATE ${TOKEN_LEDGER_SESSIONS_TABLE} SET status = ${lit(ledger.status)}, detail = ${lit(ledger.detail)} WHERE session_id = ${lit(sid)};`)
    for (const t of [TOKEN_LEDGER_TABLE, TOKEN_LEDGER_TOOLS_TABLE, TOKEN_LEDGER_COSTS_TABLE, TOKEN_LEDGER_BASH_AUTRE_TABLE, TOKEN_LEDGER_TARGETS_TABLE]) {
      parts.push(`DELETE FROM ${t} WHERE session_id = ${lit(sid)};`)
    }
    parts.push(...ledgerRowsSql(sid, ledger))
    parts.push('COMMIT;')
    runPsqlScript(db, parts.join('\n'))
    sessions.push({ session_id: sid, campaign_id: campaignId, status: ledger.status, detail: ledger.detail })
  }
  return {
    schema: TOKEN_LEDGER_REBUILD_RESULT_SCHEMA,
    campaign_id: input.campaignId,
    postgres_database: db,
    sessions_rebuilt: sessions.length,
    statuses: Object.fromEntries([...new Set(sessions.map((x) => x.status))].sort().map((st) => [st, sessions.filter((x) => x.status === st).length])),
    sessions,
  }
}

/** Motif d'echec de la periode, qui CITE le code (II.5). */
export function tokenLedgerFailureReason(ledger: TokenLedger): string {
  return `echec : grand livre des jetons ${ledger.status} pour la session ${ledger.sessionId || '(sans session_id)'} (${ledger.detail})`
}
