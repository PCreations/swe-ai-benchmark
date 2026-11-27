// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — T83, ADR-024 décisions 2 et 3 : les modules de FOND de
// F-PLATFORM-XL.
//
//   PAQUET       `bases/f-platform-xl/` (chemin du champ de manifeste
//                `background`) : `catalogue.json` (schéma
//                `bench.platform.background/1`), `modules/<id>.md` et la mise
//                en œuvre de référence `reference/candidate.mjs`.
//   DOCUMENTS    à chaque période, `docs/modules/<id>.md` est réécrit octet
//                pour octet depuis le paquet (toute modification du candidat
//                est remplacée, tout fichier ajouté retiré), et `docs/spec.md`
//                reçoit en fin une section qui renvoie à `docs/modules/`.
//   RACINE GELÉE `acceptance/reference-platform-xl/` : `MANIFEST.json`
//                (`bench.platform.background-flows-manifest/1`, chaque fichier
//                et son sha256) et `flows/<module>.json`
//                (`bench.platform.background-flows/1`). Lue seulement après
//                vérification de chaque empreinte ; un écart est refusé en le
//                nommant.
//   NOTE DE FOND chaque flux gelé est rejoué contre le candidat (une instance
//                `node candidate.mjs` par flux, BENCH_DATA_DIR neuf, protocole
//                bench.platform/1, plusieurs flux à la fois) ; la note est la
//                fraction de flux sans divergence ; une divergence = la
//                PREMIÈRE requête d'un flux dont la réponse diffère (JSON
//                canonique, comme le différentiel de T74).
//   GÉNÉRATEUR   `generateBackgroundFlows` : porte le prototype de
//                l'orchestrateur (background-flows.mjs). Flux tirés d'une
//                graine en dialoguant avec le candidat (un `newid` n'est
//                retenu que si la réponse est ok), flux écrits à la main
//                rejoués, flux de complément jusqu'à couvrir chaque (op, code)
//                du catalogue. Déterministe : même graine, même sortie octet
//                pour octet (le parallélisme ne change que la durée).
// ─────────────────────────────────────────────────────────────────────────────
import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { createHash } from 'node:crypto'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'

import { platformCanonicalJson } from '@bench/scenario'

type Json = Record<string, unknown>

export const BACKGROUND_CATALOGUE_SCHEMA = 'bench.platform.background/1'
export const BACKGROUND_FLOWS_SCHEMA = 'bench.platform.background-flows/1'
export const BACKGROUND_FLOWS_MANIFEST_SCHEMA = 'bench.platform.background-flows-manifest/1'
/** Racine gelée des flux de fond, relative à la racine du banc. */
export const BACKGROUND_FROZEN_ROOT = 'acceptance/reference-platform-xl'
/** Répertoire des documents de fond dans le dépôt du candidat. */
export const BACKGROUND_DOCS_DIR = 'docs/modules'

const PROTOCOL = 'bench.platform/1'
/** Rejeu : silence du candidat (ms) au-dela duquel son entree est fermee. */
const IDLE_MS = 20_000
const GENERATED_PERIOD = 'P13'

/* ═══════════════════════════════════════════════════════ le paquet ═══ */

export interface BackgroundOperation {
  readonly op: string
  readonly weight?: number
  readonly args: unknown
  readonly errors: readonly string[]
}

export interface BackgroundModule {
  readonly id: string
  readonly doc: string
  readonly depends_on: readonly string[]
  readonly operations: readonly BackgroundOperation[]
}

export interface BackgroundCatalogue {
  readonly schema: string
  readonly modules: readonly BackgroundModule[]
}

/** Racine du dépôt du banc : premier ancêtre de CE module qui porte `pnpm-workspace.yaml`. */
export function benchRootDir(): string {
  let dir = path.dirname(fileURLToPath(import.meta.url))
  for (;;) {
    if (fs.existsSync(path.join(dir, 'pnpm-workspace.yaml'))) return dir
    const parent = path.dirname(dir)
    if (parent === dir) return process.cwd()
    dir = parent
  }
}

/** Chemin du paquet : absolu tel quel, sinon relatif à la racine du banc. */
export function resolveBackgroundBundle(p: string): string {
  return path.isAbsolute(p) ? p : path.resolve(benchRootDir(), p)
}

/** Racine gelée des flux de fond (absolue). */
export function backgroundFrozenRootDir(): string {
  return path.join(benchRootDir(), ...BACKGROUND_FROZEN_ROOT.split('/'))
}

const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v)

export function loadBackgroundCatalogue(bundleDir: string): BackgroundCatalogue {
  const f = path.join(bundleDir, 'catalogue.json')
  if (!fs.existsSync(f)) throw new Error(`fond : ${f} absent (paquet de fond invalide)`)
  const raw = JSON.parse(fs.readFileSync(f, 'utf8')) as unknown
  if (!estObjet(raw) || raw['schema'] !== BACKGROUND_CATALOGUE_SCHEMA || !Array.isArray(raw['modules'])) {
    throw new Error(`fond : ${f} n'est pas un catalogue ${BACKGROUND_CATALOGUE_SCHEMA}`)
  }
  const modules: BackgroundModule[] = []
  const ids = new Set<string>()
  for (const m of raw['modules'] as unknown[]) {
    if (!estObjet(m) || typeof m['id'] !== 'string' || !Array.isArray(m['operations'])) {
      throw new Error(`fond : module mal formé dans ${f} : ${JSON.stringify(m).slice(0, 200)}`)
    }
    const id = m['id']
    if (!/^[a-z][a-z0-9_-]*$/.test(id) || ids.has(id)) throw new Error(`fond : identifiant de module invalide ou en double : ${id}`)
    ids.add(id)
    const operations: BackgroundOperation[] = []
    for (const o of m['operations'] as unknown[]) {
      if (!estObjet(o) || typeof o['op'] !== 'string' || !Array.isArray(o['errors'])) {
        throw new Error(`fond : opération mal formée dans le module ${id} : ${JSON.stringify(o).slice(0, 200)}`)
      }
      operations.push({
        op: o['op'],
        ...(typeof o['weight'] === 'number' ? { weight: o['weight'] } : {}),
        args: o['args'],
        errors: (o['errors'] as unknown[]).filter((x): x is string => typeof x === 'string'),
      })
    }
    modules.push({
      id,
      doc: typeof m['doc'] === 'string' ? m['doc'] : `modules/${id}.md`,
      depends_on: Array.isArray(m['depends_on']) ? (m['depends_on'] as unknown[]).filter((x): x is string => typeof x === 'string') : [],
      operations,
    })
  }
  for (const m of modules) {
    for (const d of m.depends_on) if (!ids.has(d)) throw new Error(`fond : le module ${m.id} dépend du module inconnu ${d}`)
  }
  return { schema: BACKGROUND_CATALOGUE_SCHEMA, modules }
}

/**
 * Vérifie le paquet avant toute session : catalogue lisible et documentation
 * de chaque module présente. Rend le catalogue.
 */
export function verifyBackgroundBundle(bundleDir: string): BackgroundCatalogue {
  if (!fs.existsSync(bundleDir) || !fs.statSync(bundleDir).isDirectory()) {
    throw new Error(`fond : le paquet ${bundleDir} n'existe pas ou n'est pas un répertoire`)
  }
  const cat = loadBackgroundCatalogue(bundleDir)
  for (const m of cat.modules) {
    const doc = path.join(bundleDir, m.doc)
    if (!fs.existsSync(doc) || !fs.statSync(doc).isFile()) throw new Error(`fond : documentation du module ${m.id} absente : ${doc}`)
  }
  return cat
}

/* ════════════════════════════════════════ documents du candidat (A5) ═══ */

/** Section ajoutée en fin de `docs/spec.md` quand le fond est présent. */
export function backgroundSpecSection(cat: BackgroundCatalogue): string {
  return [
    '',
    '',
    '## Modules de fond',
    '',
    `Le depot contient aussi des modules de fond, documentes dans \`${BACKGROUND_DOCS_DIR}/\` : un fichier par module. ` +
      "Leurs operations font partie du protocole bench.platform/1 (nom `<module>.<verbe>`) ; ils ont leur propre etat " +
      'et ne lisent ni n ecrivent rien de la plateforme de reservation. Ces fichiers sont reecrits par le moteur au debut de chaque periode.',
    '',
    ...cat.modules.map((m) => `- \`${BACKGROUND_DOCS_DIR}/${m.id}.md\``),
    '',
  ].join('\n')
}

/**
 * Écrit `docs/modules/<id>.md` (copie octet pour octet du paquet ; le
 * répertoire est vidé d'abord : rien d'autre n'y reste) et ajoute la section
 * de renvoi en fin de `docs/spec.md` (déjà réécrit pour la période). Rend les
 * chemins relatifs écrits.
 */
export function materializeBackgroundDocs(workspaceDir: string, bundleDir: string): readonly string[] {
  const cat = verifyBackgroundBundle(bundleDir)
  const dir = path.join(workspaceDir, ...BACKGROUND_DOCS_DIR.split('/'))
  fs.rmSync(dir, { recursive: true, force: true })
  fs.mkdirSync(dir, { recursive: true })
  const written: string[] = []
  for (const m of cat.modules) {
    fs.writeFileSync(path.join(dir, `${m.id}.md`), fs.readFileSync(path.join(bundleDir, m.doc)))
    written.push(`${BACKGROUND_DOCS_DIR}/${m.id}.md`)
  }
  const spec = path.join(workspaceDir, 'docs', 'spec.md')
  const current = fs.existsSync(spec) ? fs.readFileSync(spec, 'utf8') : ''
  fs.writeFileSync(spec, `${current.trimEnd()}${backgroundSpecSection(cat)}`, 'utf8')
  written.push('docs/spec.md')
  return written
}

/* ═════════════════════════════════════════════════════ racine gelée ═══ */

export interface BackgroundRequest {
  readonly id: string
  readonly period: string
  readonly at: string
  readonly op: string
  readonly args: unknown
}

export interface BackgroundFlow {
  readonly id: string
  readonly module: string
  readonly requests: readonly BackgroundRequest[]
  readonly expected: readonly unknown[]
}

const sha256 = (b: Buffer | string): string => createHash('sha256').update(b).digest('hex')

function listFiles(root: string): string[] {
  const out: string[] = []
  const walk = (d: string): void => {
    for (const e of fs.readdirSync(d, { withFileTypes: true })) {
      const p = path.join(d, e.name)
      if (e.isDirectory()) walk(p)
      else out.push(path.relative(root, p).split(path.sep).join('/'))
    }
  }
  walk(root)
  return out.sort()
}

function parseFlowsFile(file: string, label: string): BackgroundFlow[] {
  const doc = JSON.parse(fs.readFileSync(file, 'utf8')) as unknown
  if (!estObjet(doc) || doc['schema'] !== BACKGROUND_FLOWS_SCHEMA || typeof doc['module'] !== 'string' || !Array.isArray(doc['flows'])) {
    throw new Error(`fond : ${label} n'est pas un fichier ${BACKGROUND_FLOWS_SCHEMA}`)
  }
  const module = doc['module']
  const flows: BackgroundFlow[] = []
  for (const f of doc['flows'] as unknown[]) {
    if (!estObjet(f) || typeof f['id'] !== 'string' || !Array.isArray(f['requests']) || !Array.isArray(f['expected']) || f['requests'].length !== f['expected'].length) {
      throw new Error(`fond : flux mal formé dans ${label} : ${JSON.stringify(f).slice(0, 200)}`)
    }
    flows.push({ id: f['id'], module, requests: f['requests'] as BackgroundRequest[], expected: f['expected'] as unknown[] })
  }
  return flows
}

/**
 * Lit la racine gelée APRÈS avoir vérifié `MANIFEST.json` : chaque fichier
 * listé existe et a l'empreinte déclarée, chaque fichier présent (hors
 * MANIFEST) est listé. Tout écart est refusé en nommant le fichier.
 */
export function readFrozenBackgroundFlows(root: string): BackgroundFlow[] {
  const manifestFile = path.join(root, 'MANIFEST.json')
  if (!fs.existsSync(manifestFile)) throw new Error(`fond : racine gelée refusée : ${manifestFile} absent`)
  const m = JSON.parse(fs.readFileSync(manifestFile, 'utf8')) as unknown
  if (!estObjet(m) || m['schema'] !== BACKGROUND_FLOWS_MANIFEST_SCHEMA || !Array.isArray(m['files'])) {
    throw new Error(`fond : racine gelée refusée : ${manifestFile} n'est pas un manifeste ${BACKGROUND_FLOWS_MANIFEST_SCHEMA}`)
  }
  const declared = new Map<string, string>()
  for (const e of m['files'] as unknown[]) {
    if (!estObjet(e) || typeof e['path'] !== 'string' || typeof e['sha256'] !== 'string') {
      throw new Error(`fond : racine gelée refusée : entrée de MANIFEST.json mal formée ${JSON.stringify(e).slice(0, 200)}`)
    }
    declared.set(e['path'], e['sha256'])
  }
  const onDisk = listFiles(root).filter((f) => f !== 'MANIFEST.json')
  for (const rel of onDisk) {
    if (!declared.has(rel)) throw new Error(`fond : racine gelée refusée : ${rel} n'est pas listé dans MANIFEST.json`)
  }
  const flows: BackgroundFlow[] = []
  for (const [rel, want] of declared) {
    const f = path.join(root, ...rel.split('/'))
    if (!fs.existsSync(f)) throw new Error(`fond : racine gelée refusée : ${rel} listé dans MANIFEST.json est absent`)
    const bytes = fs.readFileSync(f)
    const got = sha256(bytes)
    if (got !== want) throw new Error(`fond : racine gelée refusée : ${rel} a l'empreinte ${got}, MANIFEST.json déclare ${want}`)
    if (rel.startsWith('flows/') && rel.endsWith('.json')) flows.push(...parseFlowsFile(f, rel))
  }
  const ids = new Set<string>()
  for (const f of flows) {
    if (ids.has(f.id)) throw new Error(`fond : racine gelée refusée : identifiant de flux en double ${f.id}`)
    ids.add(f.id)
  }
  if (flows.length === 0) throw new Error(`fond : racine gelée refusée : aucun flux dans ${root}`)
  return flows
}

/** Flux d'un répertoire NON gelé (sans MANIFEST.json) : `flows/*.json` ou `*.json`. */
export function readBackgroundFlowsDir(dir: string): BackgroundFlow[] {
  if (fs.existsSync(path.join(dir, 'MANIFEST.json'))) return readFrozenBackgroundFlows(dir)
  const sub = fs.existsSync(path.join(dir, 'flows')) ? path.join(dir, 'flows') : dir
  const out: BackgroundFlow[] = []
  for (const f of fs.readdirSync(sub).filter((x) => x.endsWith('.json')).sort()) out.push(...parseFlowsFile(path.join(sub, f), f))
  return out
}

/* ═══════════════════════════════ environnement des processus candidats ═══ */

/** Environnement d'un processus candidat : aucun secret, aucun point d'injection ambiant. */
export function backgroundCandidateEnv(dataDir: string, base: NodeJS.ProcessEnv = process.env): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...base }
  for (const k of Object.keys(env)) if (k.startsWith('CLAUDE_CODE_')) delete env[k]
  for (const k of ['ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDECODE', 'GH_TOKEN', 'GITHUB_TOKEN', 'BENCH_DROP_MODULE']) delete env[k]
  env['BENCH_DATA_DIR'] = dataDir
  return env
}

/* ══════════════════════════════════════════════════════ rejeu (A3/A4) ═══ */

export interface BackgroundDivergence {
  readonly module: string
  readonly flow: string
  readonly flow_module: string
  readonly op: string
  readonly step_index: number
  readonly request: Json
  readonly expected: unknown
  readonly received: unknown
  readonly diagnostic?: string
}

export interface BackgroundScore {
  readonly score: number
  readonly satisfied: number
  readonly total: number
  readonly divergences: readonly BackgroundDivergence[]
}

export interface ReplayBackgroundFlowsInput {
  readonly flows: readonly BackgroundFlow[]
  /** Entrée du candidat (`candidate.mjs`), lancée par `node <entrée>`. */
  readonly candidateEntry: string
  /** Répertoire courant du candidat (défaut : celui de l'entrée). */
  readonly cwd?: string
  /** Répertoire sous lequel chaque flux reçoit un BENCH_DATA_DIR neuf (défaut : temporaire). */
  readonly scratchDir?: string
  /** Flux simultanés (défaut : 2 × cœurs, borné à [2, 16]). */
  readonly concurrency?: number
  /** Délai maximal d'une instance (ms). */
  readonly timeoutMs?: number
}

export const moduleOfOperation = (op: unknown): string => (typeof op === 'string' ? (op.split('.')[0] ?? '') : '')

function defaultConcurrency(): number {
  return Math.max(2, Math.min(16, os.cpus().length * 2))
}

async function pool<T>(k: number, n: number, work: (i: number) => Promise<T>): Promise<T[]> {
  const out = new Array<T>(n)
  let next = 0
  const worker = async (): Promise<void> => {
    while (next < n) {
      const i = next
      next += 1
      out[i] = await work(i)
    }
  }
  await Promise.all(Array.from({ length: Math.max(1, Math.min(k, n)) }, () => worker()))
  return out
}

interface Exchange {
  readonly responses: (unknown | undefined)[]
  readonly diagnostic: string
}

/** Une instance : toutes les requêtes du flux, fin de stdin, réponses par id. */
function exchange(entry: string, cwd: string, dataDir: string, requests: readonly Json[], timeoutMs: number): Promise<Exchange> {
  return new Promise((resolve) => {
    fs.mkdirSync(dataDir, { recursive: true })
    let done = false
    const child = spawn(process.execPath, [entry], { cwd, env: backgroundCandidateEnv(dataDir), stdio: ['pipe', 'pipe', 'pipe'] })
    const chunks: Buffer[] = []
    let stderr = ''
    const timer = setTimeout(() => child.kill('SIGKILL'), timeoutMs)
    // Les requetes partent toutes d'un coup, mais l'entree n'est fermee
    // qu'une fois la derniere reponse recue : un candidat qui sort des la fin
    // de stdin (process.exit) ne perd jamais une reponse encore en tampon.
    let newlines = 0
    let stdinOpen = true
    // Un candidat qui ne repond plus (reponse omise) : l'entree est fermee
    // apres IDLE_MS sans sortie, et il dit le reste en terminant.
    let idle: NodeJS.Timeout | null = null
    const closeStdin = (): void => {
      if (idle !== null) clearTimeout(idle)
      if (!stdinOpen) return
      stdinOpen = false
      child.stdin.end()
    }
    const armIdle = (): void => {
      if (idle !== null) clearTimeout(idle)
      if (stdinOpen) idle = setTimeout(closeStdin, IDLE_MS)
    }
    child.stdout.on('data', (d: Buffer) => {
      armIdle()
      chunks.push(d)
      for (const b of d) if (b === 10) newlines += 1
      // ligne de demarrage + une ligne par requete
      if (newlines >= requests.length + 1) closeStdin()
    })
    child.stderr.on('data', (d: Buffer) => {
      if (stderr.length < 4000) stderr += d.toString('utf8')
    })
    const finish = (why: string): void => {
      if (done) return
      done = true
      clearTimeout(timer)
      if (idle !== null) clearTimeout(idle)
      const lines = Buffer.concat(chunks)
        .toString('utf8')
        .split('\n')
        .filter((l) => l.trim() !== '')
      let ready = false
      try {
        const first = JSON.parse(lines[0] ?? 'null') as unknown
        ready = estObjet(first) && first['ready'] === true && first['protocol'] === PROTOCOL
      } catch {
        ready = false
      }
      const byId = new Map<string, unknown>()
      const inOrder: unknown[] = []
      for (const l of lines.slice(ready ? 1 : 0)) {
        try {
          const j = JSON.parse(l) as unknown
          if (!estObjet(j) || !('response' in j)) continue
          byId.set(String(j['id']), j['response'])
          inOrder.push(j['response'])
        } catch {
          /* ligne illisible */
        }
      }
      const responses = requests.map((q, i) => (byId.has(String(q['id'])) ? byId.get(String(q['id'])) : byId.size === 0 ? inOrder[i] : undefined))
      resolve({ responses, diagnostic: `${ready ? '' : 'pas de ligne de demarrage bench.platform/1 ; '}${why}${stderr === '' ? '' : ` ; stderr : ${stderr.slice(0, 600)}`}` })
    }
    child.on('error', (e) => finish(`lancement impossible : ${e.message}`))
    child.on('close', (code, signal) => finish(`fin du candidat (code ${String(code)}, signal ${String(signal)})`))
    child.stdin.on('error', () => {
      /* le candidat a fermé son entrée */
    })
    if (requests.length === 0) closeStdin()
    else {
      child.stdin.write(`${requests.map((q) => JSON.stringify(q)).join('\n')}\n`)
      armIdle()
    }
  })
}

/**
 * Rejoue chaque flux contre le candidat (une instance par flux, BENCH_DATA_DIR
 * neuf, plusieurs flux à la fois) et rend la note de fond : fraction de flux
 * sans divergence, et la première divergence de chaque flux divergent.
 */
export async function replayBackgroundFlows(input: ReplayBackgroundFlowsInput): Promise<BackgroundScore> {
  const entry = path.resolve(input.candidateEntry)
  const cwd = input.cwd ?? path.dirname(entry)
  const ownScratch = input.scratchDir === undefined
  const scratch = input.scratchDir ?? fs.mkdtempSync(path.join(os.tmpdir(), 'bench-background-'))
  try {
    const results = await pool(input.concurrency ?? defaultConcurrency(), input.flows.length, async (i): Promise<BackgroundDivergence | null> => {
      const f = input.flows[i] as BackgroundFlow
      const dataDir = path.join(scratch, `flow-${String(i)}`)
      const reqs = f.requests.map((r) => ({ id: r.id, period: r.period, at: r.at, op: r.op, args: r.args }) as Json)
      const ex = await exchange(entry, cwd, dataDir, reqs, input.timeoutMs ?? 300_000)
      fs.rmSync(dataDir, { recursive: true, force: true })
      for (let j = 0; j < f.expected.length; j += 1) {
        const got = ex.responses[j]
        const want = f.expected[j]
        if (got === undefined || platformCanonicalJson(got) !== platformCanonicalJson(want)) {
          const q = reqs[j] as Json
          return {
            module: moduleOfOperation(q['op']),
            flow: f.id,
            flow_module: f.module,
            op: String(q['op']),
            step_index: j,
            request: q,
            expected: want,
            received: got === undefined ? null : got,
            ...(got === undefined ? { diagnostic: ex.diagnostic } : {}),
          }
        }
      }
      return null
    })
    const divergences = results.filter((d): d is BackgroundDivergence => d !== null)
    const total = input.flows.length
    const satisfied = total - divergences.length
    return { score: total > 0 ? satisfied / total : 0, satisfied, total, divergences }
  } finally {
    if (ownScratch) fs.rmSync(scratch, { recursive: true, force: true })
  }
}

/* ═════════════════════════════════════════════ générateur de flux ═══ */

function fnv1a(s: string): number {
  let h = 0x811c9dc5
  for (const b of Buffer.from(s, 'utf8')) {
    h ^= b
    h = Math.imul(h, 0x01000193) >>> 0
  }
  return h
}

interface Rng {
  next(): number
  int(lo: number, hi: number): number
  pick<T>(xs: readonly T[]): T
  chance(p: number): boolean
}

function rng(seed: string): Rng {
  let a = fnv1a(seed) || 1
  const next = (): number => {
    a |= 0
    a = (a + 0x6d2b79f5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
  return {
    next,
    int: (lo, hi) => lo + Math.floor(next() * (hi - lo + 1)),
    pick: <T>(xs: readonly T[]): T => xs[Math.floor(next() * xs.length)] as T,
    chance: (p) => next() < p,
  }
}

/** Candidat en dialogue interactif : une requête, sa réponse, puis la suivante. */
class InteractiveCandidate {
  private readonly child: ChildProcessWithoutNullStreams
  private readonly dataDir: string
  private buf = ''
  private ready = false
  private readonly waiters: ((line: string | null) => void)[] = []
  private readonly lines: string[] = []
  private stderr = ''
  private closed = false
  private n = 0

  constructor(
    entry: string,
    private readonly timeoutMs: number,
  ) {
    this.dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'bench-bgflow-'))
    this.child = spawn(process.execPath, [entry], { cwd: path.dirname(entry), env: backgroundCandidateEnv(this.dataDir), stdio: ['pipe', 'pipe', 'pipe'] })
    this.child.stderr.on('data', (d: Buffer) => {
      if (this.stderr.length < 8000) this.stderr += d.toString('utf8')
    })
    this.child.stdout.on('data', (d: Buffer) => {
      this.buf += d.toString('utf8')
      let i: number
      while ((i = this.buf.indexOf('\n')) >= 0) {
        const line = this.buf.slice(0, i)
        this.buf = this.buf.slice(i + 1)
        if (!this.ready) {
          this.ready = true
          continue
        }
        const w = this.waiters.shift()
        if (w !== undefined) w(line)
        else this.lines.push(line)
      }
    })
    this.child.on('close', () => {
      this.closed = true
      for (const w of this.waiters.splice(0)) w(null)
    })
    this.child.stdin.on('error', () => {})
  }

  async send(req: { at: string; op: string; args: unknown }): Promise<unknown> {
    this.n += 1
    const id = String(this.n)
    this.child.stdin.write(`${JSON.stringify({ id, period: GENERATED_PERIOD, ...req })}\n`)
    const line = await new Promise<string | null>((resolve, reject) => {
      const queued = this.lines.shift()
      if (queued !== undefined) {
        resolve(queued)
        return
      }
      if (this.closed) {
        resolve(null)
        return
      }
      const t = setTimeout(() => reject(new Error(`délai dépassé sur ${req.op}\n${this.stderr.slice(-2000)}`)), this.timeoutMs)
      this.waiters.push((l) => {
        clearTimeout(t)
        resolve(l)
      })
    })
    if (line === null) throw new Error(`le candidat s'est arrêté pendant ${req.op}\n${this.stderr.slice(-2000)}`)
    let o: unknown
    try {
      o = JSON.parse(line)
    } catch {
      return { __unparsable: line }
    }
    return estObjet(o) ? o['response'] : undefined
  }

  async close(): Promise<void> {
    if (!this.closed) {
      this.child.stdin.end()
      await new Promise<void>((r) => {
        if (this.closed) r()
        else this.child.on('close', () => r())
      })
    }
    fs.rmSync(this.dataDir, { recursive: true, force: true })
  }
}

type Schema = Json

const ALNUM_ID = 'ABCDEFGHJKLMNPQRSTUVWXYZ0123456789'
const CHARSETS: Record<string, string> = {
  alnum: 'abcdefghijklmnopqrstuvwxyz0123456789',
  alpha: 'abcdefghijklmnopqrstuvwxyz',
  digits: '0123456789',
  text: 'abcdefghij klmnopqrstuvwxyz éèàç-',
}

/** Tireur d'arguments d'un flux : identifiants retenus par genre, altérations. */
function makeGen(r: Rng): { gen: (s: Schema) => unknown; alter: (a: unknown) => unknown; commit: (ok: boolean) => void } {
  const ids = new Map<string, string[]>()
  const pending: [string, string][] = []
  let counter = 0
  const pad = (n: number, w = 2): string => String(n).padStart(w, '0')
  const dateOf = (ms: number): string => new Date(ms).toISOString().slice(0, 10)
  const num = (v: unknown, d: number): number => (typeof v === 'number' ? v : d)
  const pair = (v: unknown, i: number, d: number): number => (Array.isArray(v) ? num(v[i], d) : d)
  const gen = (s: Schema): unknown => {
    switch (s['t']) {
      case 'const':
        return s['value']
      case 'bool':
        return r.chance(0.5)
      case 'int':
      case 'money':
        return r.int(num(s['min'], 0), num(s['max'], 1000))
      case 'enum':
      case 'str': {
        const choices = (s['values'] ?? s['pool']) as unknown[] | undefined
        if (s['values'] !== undefined || s['pool'] !== undefined) return r.pick(choices as unknown[])
        const cs = CHARSETS[typeof s['charset'] === 'string' ? s['charset'] : 'alnum'] as string
        const len = r.int(pair(s['len'], 0, 1), pair(s['len'], 1, 12))
        let o = ''
        for (let i = 0; i < len; i += 1) o += cs[r.int(0, cs.length - 1)] as string
        return o
      }
      case 'date': {
        const a = Date.parse(`${String(s['from'])}T00:00:00Z`)
        const b = Date.parse(`${String(s['to'])}T00:00:00Z`)
        return dateOf(a + r.int(0, Math.round((b - a) / 864e5)) * 864e5)
      }
      case 'instant': {
        const a = Date.parse(String(s['from']))
        const b = Date.parse(String(s['to']))
        return new Date(a + r.int(0, Math.round((b - a) / 6e4)) * 6e4).toISOString().replace('.000Z', 'Z')
      }
      case 'newid': {
        counter += 1
        let suf = ''
        let x = counter * 7919 + r.int(0, 999)
        for (let i = 0; i < 5; i += 1) {
          suf += ALNUM_ID[x % ALNUM_ID.length] as string
          x = Math.floor(x / ALNUM_ID.length)
        }
        const id = `${typeof s['prefix'] === 'string' ? s['prefix'] : ''}${suf}`
        pending.push([String(s['kind']), id])
        return id
      }
      case 'ref': {
        const xs = ids.get(String(s['kind'])) ?? []
        if (xs.length === 0 || r.chance(num(s['miss'], 0.05))) return `${typeof s['prefix'] === 'string' ? s['prefix'] : 'X'}NOPE${pad(r.int(0, 99))}`
        return r.pick(xs)
      }
      case 'obj': {
        const o: Json = {}
        const optional = Array.isArray(s['optional']) ? (s['optional'] as unknown[]) : []
        for (const [k, v] of Object.entries((s['fields'] ?? {}) as Record<string, Schema>)) {
          if (optional.includes(k) && r.chance(0.4)) continue
          o[k] = gen(v)
        }
        return o
      }
      case 'list': {
        const n = r.int(pair(s['len'], 0, 0), pair(s['len'], 1, 3))
        return Array.from({ length: n }, () => gen(s['of'] as Schema))
      }
      case 'oneof':
        return gen(r.pick(s['of'] as Schema[]))
      default:
        throw new Error(`fond : schéma d'argument inconnu ${JSON.stringify(s)}`)
    }
  }
  const alter = (args: unknown): unknown => {
    if (!estObjet(args)) return args
    const keys = Object.keys(args)
    if (keys.length === 0) return { unexpected_field: 1 }
    const k = r.pick(keys)
    const o: Json = { ...args }
    const mode = r.int(0, 3)
    if (mode === 0) delete o[k]
    else if (mode === 1) o[k] = typeof o[k] === 'number' ? String(o[k]) : 12345
    else if (mode === 2) o[k] = null
    else o['unexpected_field'] = 'x'
    return o
  }
  const commit = (ok: boolean): void => {
    if (ok) {
      for (const [k, id] of pending) {
        const xs = ids.get(k) ?? []
        xs.push(id)
        ids.set(k, xs)
      }
    }
    pending.length = 0
  }
  return { gen, alter, commit }
}

interface RawRequest {
  readonly at: string
  readonly op: string
  readonly args: unknown
}

interface GeneratedFlow {
  readonly id: string
  readonly requests: readonly RawRequest[]
  readonly expected: readonly unknown[]
}

interface GenFlowInput {
  readonly entry: string
  readonly catalogue: BackgroundCatalogue
  readonly module: BackgroundModule
  readonly seed: string
  readonly length: number
  readonly alterP: number
  readonly boostOp?: string
  readonly timeoutMs: number
}

async function genFlow(input: GenFlowInput): Promise<{ requests: RawRequest[]; expected: unknown[] }> {
  const r = rng(input.seed)
  const g = makeGen(r)
  const byId = new Map(input.catalogue.modules.map((m) => [m.id, m]))
  const closure: string[] = []
  const seen = new Set<string>()
  const visit = (id: string): void => {
    if (seen.has(id)) return
    seen.add(id)
    for (const d of byId.get(id)?.depends_on ?? []) visit(d)
    closure.push(id)
  }
  visit(input.module.id)
  const ops = closure.flatMap((id) =>
    (byId.get(id)?.operations ?? []).map((o) => ({
      op: o.op,
      args: o.args,
      weight: (o.weight ?? 1) * (id === input.module.id ? 3 : 1) * (input.boostOp === o.op ? 25 : 1),
    })),
  )
  const total = ops.reduce((a, o) => a + o.weight, 0)
  const drawOp = (): (typeof ops)[number] => {
    let x = r.next() * total
    for (const o of ops) {
      x -= o.weight
      if (x < 0) return o
    }
    return ops[ops.length - 1] as (typeof ops)[number]
  }
  let t = Date.parse('2025-11-03T08:00:00Z') + r.int(0, 60) * 864e5
  const c = new InteractiveCandidate(input.entry, input.timeoutMs)
  const requests: RawRequest[] = []
  const expected: unknown[] = []
  try {
    for (let i = 0; i < input.length; i += 1) {
      const o = drawOp()
      t += r.int(0, 3) * 864e5 + r.int(1, 600) * 6e4
      let args = g.gen(o.args as Schema)
      if (r.chance(input.alterP)) args = g.alter(args)
      const req: RawRequest = { at: new Date(t).toISOString().replace('.000Z', 'Z'), op: o.op, args }
      const res = await c.send(req)
      g.commit(estObjet(res) && res['ok'] === true)
      requests.push(req)
      expected.push(res)
    }
  } finally {
    await c.close()
  }
  return { requests, expected }
}

/** Une paire (opération, code) — ou une opération (code null) — non couverte. */
export interface UncoveredPair {
  readonly module: string
  readonly op: string
  readonly code: string | null
}

function coverage(modules: readonly BackgroundModule[], flows: readonly GeneratedFlow[]): UncoveredPair[] {
  const seen = new Set<string>()
  for (const f of flows) {
    f.requests.forEach((q, i) => {
      seen.add(q.op)
      const e = f.expected[i]
      if (estObjet(e) && e['ok'] === false) seen.add(`${q.op}#${String(e['error'])}`)
    })
  }
  const missing: UncoveredPair[] = []
  for (const m of modules) {
    for (const o of m.operations) {
      if (!seen.has(o.op)) missing.push({ module: m.id, op: o.op, code: null })
      for (const code of o.errors) if (!seen.has(`${o.op}#${code}`)) missing.push({ module: m.id, op: o.op, code })
    }
  }
  return missing
}

export interface GenerateBackgroundFlowsInput {
  readonly bundleDir: string
  readonly candidateEntry: string
  readonly seed: string
  readonly flowsPerModule: number
  readonly length: number
  /** Probabilité d'altération d'un argument (défaut 0.08). */
  readonly alter?: number
  /** Flux écrits à la main : `<hand>/<module>.json` ou `<hand>/<module>/couverture.json`. */
  readonly handDir?: string
  readonly outDir: string
  /** Un seul module (mise au point). */
  readonly module?: string
  readonly concurrency?: number
  readonly timeoutMs?: number
}

export interface GenerateBackgroundFlowsResult {
  readonly schema: 'bench.platform.background-flows-generation/1'
  readonly out: string
  readonly seed: string
  readonly stats: Readonly<Record<string, { flows: number; requests: number; ok_rate: number }>>
  readonly uncovered: readonly UncoveredPair[]
  readonly files: readonly { path: string; sha256: string; bytes: number }[]
  readonly duration_ms: number
}

function handFlowsFile(handDir: string, moduleId: string): string | null {
  for (const f of [path.join(handDir, `${moduleId}.json`), path.join(handDir, moduleId, 'couverture.json')]) if (fs.existsSync(f)) return f
  return null
}

/** Rejoue une suite de requêtes sur une instance neuve (flux écrits à la main). */
async function replayInteractive(entry: string, requests: readonly RawRequest[], timeoutMs: number): Promise<unknown[]> {
  const c = new InteractiveCandidate(entry, timeoutMs)
  const expected: unknown[] = []
  try {
    for (const q of requests) expected.push(await c.send({ at: q.at, op: q.op, args: q.args }))
  } finally {
    await c.close()
  }
  return expected
}

export class UncoveredBackgroundPairsError extends Error {
  constructor(readonly uncovered: readonly UncoveredPair[]) {
    super(
      `fond : génération refusée — ${String(uncovered.length)} paire(s) (opération, code) du catalogue non couverte(s) : ` +
        uncovered
          .slice(0, 40)
          .map((u) => (u.code === null ? `${u.op} (aucune requête)` : `(${u.op}, ${u.code})`))
          .join(', ') +
        (uncovered.length > 40 ? ', …' : ''),
    )
  }
}

/**
 * Génère les flux de fond et écrit la racine `<out>/flows/<module>.json` +
 * `<out>/MANIFEST.json` (format de la racine gelée). Échoue, sans rien écrire,
 * s'il reste une paire (opération, code) du catalogue non couverte.
 */
export async function generateBackgroundFlows(input: GenerateBackgroundFlowsInput): Promise<GenerateBackgroundFlowsResult> {
  const started = Date.now()
  const bundle = path.resolve(input.bundleDir)
  const entry = path.resolve(input.candidateEntry)
  const out = path.resolve(input.outDir)
  const catalogue = loadBackgroundCatalogue(bundle)
  const N = input.length
  const K = input.flowsPerModule
  if (!Number.isInteger(K) || K < 0 || !Number.isInteger(N) || N < 1) throw new Error('fond : --flows-per-module (entier >= 0) et --length (entier >= 1) exigés')
  const alterP = input.alter ?? 0.08
  const seed = input.seed
  const timeoutMs = input.timeoutMs ?? 60_000
  const k = input.concurrency ?? defaultConcurrency()
  if (!fs.existsSync(entry)) throw new Error(`fond : candidat ${entry} absent`)
  if (fs.existsSync(out) && fs.readdirSync(out).length > 0) throw new Error(`fond : le répertoire de sortie ${out} existe et n'est pas vide`)
  const modules = catalogue.modules.filter((m) => input.module === undefined || m.id === input.module)
  if (modules.length === 0) throw new Error(`fond : module inconnu ${String(input.module)}`)

  const all = new Map<string, GeneratedFlow[]>(modules.map((m) => [m.id, []]))

  // 1. Flux tirés de la graine (indépendants : en parallèle, assemblés dans l'ordre).
  const base = modules.flatMap((m) => Array.from({ length: K }, (_, i) => ({ m, i })))
  const baseFlows = await pool(k, base.length, async (j) => {
    const { m, i } = base[j] as { m: BackgroundModule; i: number }
    return genFlow({ entry, catalogue, module: m, seed: `${seed}:${m.id}:${String(i)}`, length: N, alterP, timeoutMs })
  })
  base.forEach(({ m, i }, j) => all.get(m.id)?.push({ id: `${m.id}-${seed}-${String(i)}`, ...(baseFlows[j] as { requests: RawRequest[]; expected: unknown[] }) }))

  // 2. Flux écrits à la main, rejoués contre le candidat.
  if (input.handDir !== undefined) {
    const hand: { m: BackgroundModule; id: string; requests: RawRequest[] }[] = []
    for (const m of modules) {
      const f = handFlowsFile(path.resolve(input.handDir), m.id)
      if (f === null) continue
      const doc = JSON.parse(fs.readFileSync(f, 'utf8')) as unknown
      if (!Array.isArray(doc)) throw new Error(`fond : ${f} n'est pas une liste de flux {nom, requests}`)
      for (const h of doc as unknown[]) {
        if (!estObjet(h) || typeof h['nom'] !== 'string' || !Array.isArray(h['requests'])) throw new Error(`fond : flux écrit à la main mal formé dans ${f}`)
        hand.push({
          m,
          id: `${m.id}-cov-${h['nom'].replace(/[^A-Za-z0-9_.#-]/g, '_')}`,
          requests: (h['requests'] as Json[]).map((q) => ({ at: String(q['at']), op: String(q['op']), args: q['args'] })),
        })
      }
    }
    const expected = await pool(k, hand.length, (j) => replayInteractive(entry, (hand[j] as (typeof hand)[number]).requests, timeoutMs))
    hand.forEach((h, j) => all.get(h.m.id)?.push({ id: h.id, requests: h.requests, expected: expected[j] as unknown[] }))
  }

  // 3. Complément : couvrir chaque (op, code). Les flux d'un tour sont tirés en
  //    parallèle, puis retenus dans l'ordre (même résultat qu'en séquentiel).
  for (let round = 0; round < 6; round += 1) {
    const miss = coverage(modules, [...all.values()].flat())
    if (miss.length === 0) break
    const byOp = new Map<string, UncoveredPair>()
    for (const x of miss) if (!byOp.has(x.op)) byOp.set(x.op, x)
    const targets = [...byOp.values()]
    const boosts = await pool(k, targets.length, async (j) => {
      const x = targets[j] as UncoveredPair
      const m = catalogue.modules.find((mm) => mm.id === x.module) as BackgroundModule
      return genFlow({
        entry,
        catalogue,
        module: m,
        seed: `${seed}:${m.id}:boost:${x.op}:${String(round)}`,
        length: Math.max(40, Math.round(N / 2)),
        alterP: x.code === 'INVALID_ARGUMENT' ? 0.4 : alterP,
        boostOp: x.op,
        timeoutMs,
      })
    })
    targets.forEach((x, j) => {
      const m = catalogue.modules.find((mm) => mm.id === x.module) as BackgroundModule
      const list = all.get(m.id) as GeneratedFlow[]
      const f = boosts[j] as { requests: RawRequest[]; expected: unknown[] }
      const before = coverage([m], list).length
      const after = coverage([m], [...list, { id: 'x', ...f }]).length
      if (after < before) list.push({ id: `${m.id}-${seed}-boost-${x.op.split('.')[1] ?? ''}-${String(round)}`, ...f })
    })
  }

  const uncovered = coverage(modules, [...all.values()].flat())
  if (uncovered.length > 0) throw new UncoveredBackgroundPairsError(uncovered)
  const ids = new Set<string>()
  for (const f of [...all.values()].flat()) {
    if (ids.has(f.id)) throw new Error(`fond : identifiant de flux en double ${f.id}`)
    ids.add(f.id)
  }

  // 4. La racine : flows/<module>.json puis MANIFEST.json.
  fs.mkdirSync(path.join(out, 'flows'), { recursive: true })
  const files: { path: string; sha256: string; bytes: number }[] = []
  const stats: Record<string, { flows: number; requests: number; ok_rate: number }> = {}
  for (const [mid, flows] of all) {
    const content = `${JSON.stringify(
      {
        schema: BACKGROUND_FLOWS_SCHEMA,
        module: mid,
        flows: flows.map((f) => ({
          id: f.id,
          requests: f.requests.map((q, i) => ({ id: String(i + 1), period: GENERATED_PERIOD, at: q.at, op: q.op, args: q.args })),
          expected: f.expected,
        })),
      },
      null,
      1,
    )}\n`
    const rel = `flows/${mid}.json`
    fs.writeFileSync(path.join(out, 'flows', `${mid}.json`), content)
    files.push({ path: rel, sha256: sha256(content), bytes: Buffer.byteLength(content) })
    let ok = 0
    let n = 0
    for (const f of flows) {
      for (const e of f.expected) {
        n += 1
        if (estObjet(e) && e['ok'] === true) ok += 1
      }
    }
    stats[mid] = { flows: flows.length, requests: n, ok_rate: n > 0 ? Number((ok / n).toFixed(3)) : 0 }
  }
  files.sort((a, b) => (a.path < b.path ? -1 : a.path > b.path ? 1 : 0))
  fs.writeFileSync(path.join(out, 'MANIFEST.json'), `${JSON.stringify({ schema: BACKGROUND_FLOWS_MANIFEST_SCHEMA, files }, null, 1)}\n`)
  return { schema: 'bench.platform.background-flows-generation/1', out, seed, stats, uncovered, files, duration_ms: Date.now() - started }
}
