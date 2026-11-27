import { execFileSync, spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
import * as fs from 'node:fs'
import * as os from 'node:os'

export type Json = Record<string, unknown>

export const sha256 = (s: string | Buffer): string => createHash('sha256').update(s).digest('hex')
export const nn = (n: number): string => String(n).padStart(2, '0')
export const pause = (ms: number): Promise<void> => new Promise((r) => setTimeout(r, ms))
export const isObj = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v)

/** Nombre uniforme de [0, 1) derive d'une graine textuelle (48 bits de sha256). */
export function uniform(seed: string): number {
  return createHash('sha256').update(seed, 'utf8').digest().readUIntBE(0, 6) / 2 ** 48
}

export function log(msg: string): void {
  process.stderr.write(`[sans-filet ${new Date().toISOString()}] ${msg}\n`)
}

/* ───────────────────────────────────────────────────────── PostgreSQL ── */

function socketDir(): string {
  const h = process.env['PGHOST']
  return h !== undefined && h.startsWith('/') ? h : '/var/run/postgresql'
}
const pgUser = (): string => process.env['PGUSER'] ?? os.userInfo().username
export const dsn = (db: string): string =>
  `postgresql://${encodeURIComponent(pgUser())}@/${encodeURIComponent(db)}?host=${encodeURIComponent(socketDir())}`

/** Execute un script SQL (par l'entree standard : aucune limite d'argv) ; rend la sortie brute. */
export function psql(db: string, sql: string): string {
  try {
    return execFileSync('psql', ['-tAqX', '-v', 'ON_ERROR_STOP=1', '-d', dsn(db), '-f', '-'], {
      input: sql,
      encoding: 'utf8',
      maxBuffer: 1024 * 1024 * 1024,
      stdio: ['pipe', 'pipe', 'pipe'],
    }).trim()
  } catch (e) {
    const err = e as { stdout?: string; stderr?: string; message?: string }
    throw new Error(`psql(${db}) : ${((err.stderr ?? '') + (err.stdout ?? '') + (err.message ?? '')).slice(0, 1500)}`)
  }
}

export const lit = (s: string | null | undefined): string => (s === null || s === undefined ? 'NULL' : `'${s.replace(/'/g, "''")}'`)
export const jlit = (v: unknown): string => `${lit(JSON.stringify(v ?? null))}::jsonb`
export const num = (v: number | null | undefined): string => (v === null || v === undefined || !Number.isFinite(v) ? 'NULL' : String(v))
export const bool = (v: boolean): string => (v ? 'true' : 'false')

/** Lignes d'une requete, chacune rendue en JSON (`row_to_json`) : aucun decoupage sur le contenu. */
export function rows<T = Json>(db: string, select: string): T[] {
  const out = psql(db, `SELECT row_to_json(t) FROM (${select}) t;`)
  if (out === '') return []
  return out.split('\n').filter((l) => l !== '').map((l) => JSON.parse(l) as T)
}

/* ───────────────────────────────────────────────────────── processus ── */

export function git(cwd: string, args: readonly string[], opts: { allowFail?: boolean } = {}): string {
  try {
    return execFileSync('git', ['-c', 'user.email=bench-candidate@bench.test', '-c', 'user.name=bench-candidate', '-c', 'commit.gpgsign=false', ...args], {
      cwd,
      encoding: 'utf8',
      maxBuffer: 512 * 1024 * 1024,
      stdio: ['ignore', 'pipe', 'pipe'],
    }).trim()
  } catch (e) {
    if (opts.allowFail === true) return ''
    throw new Error(`git ${args.join(' ')} (${cwd}) : ${String((e as { stderr?: string }).stderr ?? (e as Error).message).slice(0, 600)}`)
  }
}

export interface RunResult {
  readonly code: number | null
  readonly output: string
  readonly timedOut: boolean
}

/** Lance une commande dans son propre groupe de processus, avec delai ; rend code et sortie (fin gardee). */
export function run(cmd: string, args: readonly string[], opts: { cwd: string; env: NodeJS.ProcessEnv; timeoutMs: number }): Promise<RunResult> {
  return new Promise((resolve) => {
    let output = ''
    let timedOut = false
    let child: ReturnType<typeof spawn>
    try {
      child = spawn(cmd, [...args], { cwd: opts.cwd, env: opts.env, detached: true, stdio: ['ignore', 'pipe', 'pipe'] })
    } catch (e) {
      resolve({ code: null, output: String(e), timedOut: false })
      return
    }
    const add = (c: Buffer): void => {
      output += c.toString('utf8')
      if (output.length > 200_000) output = output.slice(-100_000)
    }
    child.stdout?.on('data', add)
    child.stderr?.on('data', add)
    const timer = setTimeout(() => {
      timedOut = true
      try {
        if (child.pid !== undefined) process.kill(-child.pid, 'SIGKILL')
      } catch {
        /* deja fini */
      }
    }, opts.timeoutMs)
    child.on('error', (e) => {
      clearTimeout(timer)
      resolve({ code: null, output: output + String(e), timedOut })
    })
    child.on('close', (code) => {
      clearTimeout(timer)
      resolve({ code, output, timedOut })
    })
  })
}

/** Descendants (tous niveaux) d'un ensemble de pids, lus dans /proc. */
export function descendantsOf(roots: readonly number[]): number[] {
  const parent = new Map<number, number>()
  for (const d of fs.readdirSync('/proc')) {
    if (!/^\d+$/.test(d)) continue
    try {
      const stat = fs.readFileSync(`/proc/${d}/stat`, 'utf8')
      const ppid = Number(stat.slice(stat.lastIndexOf(')') + 2).split(' ')[1])
      parent.set(Number(d), ppid)
    } catch {
      /* disparu */
    }
  }
  const out = new Set<number>(roots)
  let grew = true
  while (grew) {
    grew = false
    for (const [pid, ppid] of parent) {
      if (out.has(ppid) && !out.has(pid)) {
        out.add(pid)
        grew = true
      }
    }
  }
  return [...out]
}

/** Enfants directs de ce processus dont le repertoire courant est `cwd`. */
export function childrenWithCwd(cwd: string): number[] {
  const out: number[] = []
  let real = cwd
  try {
    real = fs.realpathSync(cwd)
  } catch {
    /* tel quel */
  }
  for (const d of fs.readdirSync('/proc')) {
    if (!/^\d+$/.test(d)) continue
    try {
      const stat = fs.readFileSync(`/proc/${d}/stat`, 'utf8')
      const ppid = Number(stat.slice(stat.lastIndexOf(')') + 2).split(' ')[1])
      if (ppid !== process.pid) continue
      if (fs.readlinkSync(`/proc/${d}/cwd`) === real) out.push(Number(d))
    } catch {
      /* disparu */
    }
  }
  return out
}

export function killTree(roots: readonly number[]): void {
  const all = descendantsOf(roots)
  for (const sig of ['SIGTERM', 'SIGKILL'] as const) {
    for (const p of all.reverse()) {
      try {
        process.kill(p, sig)
      } catch {
        /* deja fini */
      }
    }
  }
}

export function rmrf(p: string): void {
  try {
    fs.rmSync(p, { recursive: true, force: true, maxRetries: 3 })
  } catch {
    /* reste retente plus tard */
  }
}

export function writeFileEnsured(file: string, content: string): void {
  fs.mkdirSync(file.slice(0, file.lastIndexOf('/')), { recursive: true })
  try {
    if (!fs.lstatSync(file).isFile()) fs.rmSync(file, { recursive: true, force: true })
  } catch {
    /* absent */
  }
  fs.writeFileSync(file, content, 'utf8')
}
