// Manifest, path of steps, and clause / contract differences between steps.
import * as fs from 'node:fs'
import * as path from 'node:path'

import { PLATFORM_CLAUSES_IN_FORCE, type PlatformClause } from './bricks.js'
import { contractEn } from './english.js'
import { isObj, sha256, type Json } from './util.js'

/** Method instruction of arm D: the exact English equivalent of the NET study's ATDD + SOLID instruction (arms M/H). */
export const NET_METHOD_INSTRUCTION =
  "Method: develop with ATDD — first write the acceptance tests, from the ticket's criteria, then the code that makes them pass — and follow the SOLID principles."
/** The French original (docs/pilot/experience-f-platform-net-preenregistrement.md), kept for reference only. */
export const NET_METHOD_INSTRUCTION_FR =
  "Méthode : développe en ATDD — écris d'abord les tests d'acceptation, à partir des critères du ticket, puis le code qui les fait passer — et respecte les principes SOLID."
export const NET_METHOD_INSTRUCTION_SHA256 = sha256(NET_METHOD_INSTRUCTION)

export type StepType = 'initial' | 'advance' | 'jump' | 'rollback' | 'redesign'

export interface StepTarget {
  readonly period: number
  readonly revision: number
}

export interface Guard {
  readonly max_turns: number
  readonly max_usd: number
  readonly max_minutes: number
}

/** The only models a study session may be launched with. Anything else is refused when the manifest is loaded. */
export const ALLOWED_MODELS: readonly string[] = ['claude-sonnet-5-5', 'claude-opus-5-5']
export const EFFORT_LEVELS: readonly string[] = ['low', 'medium', 'high', 'xhigh', 'max']

/** Model and effort of a role: always explicit in the manifest, never defaulted. */
export interface Role {
  readonly model: string
  readonly effort: string
}

/**
 * Which targeted sequences the hidden measure replays through the interface (null = no limit). Clauses changed by the
 * step (entering, restored): all their sequences of at most `max_steps_per_changed_sequence` steps. Older clauses, in
 * an order drawn by seed (pairing key + step, hence identical across arms): the shortest sequence of each, if it has at
 * most `max_steps_per_sequence` steps, until `old_clauses` clauses or `max_steps_total` steps are reached.
 */
export interface UiSampling {
  readonly max_steps_total: number | null
  readonly max_steps_per_sequence: number | null
  readonly max_steps_per_changed_sequence: number | null
  readonly old_clauses: number | null
}

/** Default sampling: keeps a hidden interface measurement under about 10 minutes at every step of the pilot path. */
export const DEFAULT_UI_SAMPLING: UiSampling = { max_steps_total: 3000, max_steps_per_sequence: 150, max_steps_per_changed_sequence: 400, old_clauses: null }

export interface Arm extends Role {
  readonly id: string
  /** null: delivery instruction only (arm T). */
  readonly instruction: string | null
  /** false: the arm is declared but not played. */
  readonly enabled: boolean
  /** Directory of skills installed for every session of the arm (absolute), or null. */
  readonly skills_dir: string | null
  /** Names of the skills found in `skills_dir`. */
  readonly skills: readonly string[]
  /** Sibling skills that the installed skills link to and that are not in `skills_dir`. */
  readonly missing_skill_refs: readonly string[]
}

/** Skills of a directory (`<name>/SKILL.md`) and the sibling skills their Markdown files link to but that are absent. */
export function inspectSkills(dir: string): { skills: string[]; missing: string[] } {
  const skills = fs.readdirSync(dir, { withFileTypes: true }).filter((e) => e.isDirectory() && fs.existsSync(path.join(dir, e.name, 'SKILL.md'))).map((e) => e.name).sort()
  const refs = new Set<string>()
  const walk = (d: string): void => {
    for (const e of fs.readdirSync(d, { withFileTypes: true })) {
      const f = path.join(d, e.name)
      if (e.isDirectory()) walk(f)
      else if (e.name.endsWith('.md')) for (const m of fs.readFileSync(f, 'utf8').matchAll(/\]\((?:\.\.\/)+([A-Za-z0-9_-]+)\/SKILL\.md[^)]*\)/g)) refs.add(m[1] as string)
    }
  }
  for (const s of skills) walk(path.join(dir, s))
  return { skills, missing: [...refs].filter((r) => !skills.includes(r)).sort() }
}

export interface Manifest {
  readonly id: string
  readonly root: string
  readonly database: string
  /** Arms that are played (`enabled` not false). An arm is entirely defined here: id, free instruction, model, effort. */
  readonly arms: readonly Arm[]
  readonly disabled_arms: readonly Arm[]
  readonly repetitions: number
  readonly path: readonly StepTarget[]
  /** Number of steps played (prefix of the path). */
  readonly steps: number
  readonly request: { readonly include_clarifications: boolean }
  /** Product owner answering `ask-po` questions of the implementing agent. */
  readonly po: Role & { readonly enabled: boolean; readonly max_questions_per_session: number; readonly max_questions_per_step: number; readonly guard: Guard }
  readonly split: Role & { readonly enabled: boolean; readonly max_tickets: number }
  readonly acceptance: { readonly max_fix_turns: number }
  /** Hidden asynchronous measure. `concurrency`: measures of one trajectory running at once. `ui_old_clauses`: null =
   *  every clause in force is replayed through the interface; N = the step's clauses plus N older ones drawn by seed. */
  readonly measure: { readonly concurrency: number; readonly ui: UiSampling }
  readonly incidents: { readonly probability: number }
  readonly qa: Role & { readonly enabled: boolean; readonly every: number; readonly guard: Guard }
  readonly probes: Role & { readonly steps: readonly number[]; readonly max_fix_turns: number; readonly max_usd: number; readonly next_ticket: boolean }
  readonly guard: Guard
  readonly session: { readonly pid_namespace: boolean; readonly max_retries: number }
  readonly ui: { readonly oracle: string; readonly stub_failures: readonly { clause: string; steps: readonly number[]; arm?: string }[] }
  readonly backup: { readonly minutes: number; readonly repo: string | null; readonly remote: string | null; readonly branch: string }
  readonly parallel: number
  /** Dry run only: writes the target (period, revision) into the CLAUDE_CONFIG_DIR, for the fake candidate. */
  readonly dry_run_expose_target: boolean
  readonly sha256: string
}

/** Default pilot path: 29 steps (see README). 'R' is a screen redesign (next UI revision, same period). */
export function defaultPath(): StepTarget[] {
  const seq: (number | 'R')[] = [1, 2, 3, 4, 5, 6, 'R', 7, 8, 9, 7, 10, 11, 12, 'R', 13, 14, 13, 16, 17, 18, 19, 'R', 20, 21, 22, 20, 23, 24]
  const out: StepTarget[] = []
  let p = 0
  let r = 0
  for (const s of seq) {
    if (s === 'R') r += 1
    else p = s
    out.push({ period: p, revision: r })
  }
  return out
}

const numOr = (v: unknown, d: number): number => (typeof v === 'number' && Number.isFinite(v) ? v : d)
const strOr = <T>(v: unknown, d: T): string | T => (typeof v === 'string' && v !== '' ? v : d)

function guardOf(v: unknown, d: Guard): Guard {
  const o = isObj(v) ? v : {}
  return { max_turns: numOr(o['max_turns'], d.max_turns), max_usd: numOr(o['max_usd'], d.max_usd), max_minutes: numOr(o['max_minutes'], d.max_minutes) }
}

export function loadManifest(file: string, opts: { allowMissingSkillRefs?: boolean } = {}): Manifest {
  const text = fs.readFileSync(file, 'utf8')
  const m = JSON.parse(text) as Json
  const fail = (why: string): never => {
    throw new Error(`manifest ${file}: ${why}`)
  }
  const id = typeof m['id'] === 'string' && /^[a-z0-9][a-z0-9-]{1,40}$/.test(m['id']) ? m['id'] : fail('`id` missing or invalid ([a-z0-9-], 2 to 41 characters)')
  const root = typeof m['root'] === 'string' ? path.resolve(path.dirname(file), m['root']) : fail('`root` missing')
  const role = (v: unknown, where: string): Role => {
    const o = isObj(v) ? v : {}
    const model = o['model']
    const effort = o['effort']
    if (typeof model !== 'string') return fail(`${where}.model missing: every role declares its model explicitly`)
    if (!ALLOWED_MODELS.includes(model)) return fail(`${where}.model ${JSON.stringify(model)} refused: allowed models are ${ALLOWED_MODELS.join(', ')}`)
    if (typeof effort !== 'string' || !EFFORT_LEVELS.includes(effort)) return fail(`${where}.effort missing or invalid (${EFFORT_LEVELS.join(', ')}): every role declares its effort explicitly`)
    return { model, effort }
  }
  const armsRaw = Array.isArray(m['arms']) ? (m['arms'] as unknown[]) : fail('`arms` missing')
  const arms: Arm[] = armsRaw.map((b, i) => {
    if (!isObj(b) || typeof b['id'] !== 'string' || !/^[A-Za-z0-9]{1,8}$/.test(b['id'])) return fail(`arms[${String(i)}].id invalid`)
    const c = b['instruction']
    let skills_dir: string | null = null
    let skills: string[] = []
    let missing: string[] = []
    if (b['skills_dir'] !== undefined && b['skills_dir'] !== null) {
      if (typeof b['skills_dir'] !== 'string') return fail(`arms[${String(i)}].skills_dir must be a path`)
      skills_dir = path.resolve(path.dirname(file), b['skills_dir'])
      if (!fs.existsSync(skills_dir)) return fail(`arms[${String(i)}].skills_dir ${skills_dir} does not exist`)
      const found = inspectSkills(skills_dir)
      skills = found.skills
      missing = found.missing
      if (skills.length === 0) return fail(`arms[${String(i)}].skills_dir ${skills_dir} contains no skill (<name>/SKILL.md)`)
      // An arm must not be launched lame without anyone knowing: sibling skills that are referenced but absent
      // refuse the manifest, unless the arm says explicitly that this is accepted.
      if (missing.length > 0 && b['allow_missing_skill_refs'] !== true && opts.allowMissingSkillRefs !== true) {
        return fail(`arms[${String(i)}] (${String(b['id'])}): skills ${skills.join(', ')} link to sibling skills that are not in ${skills_dir}: ${missing.join(', ')} — provide them, or set "allow_missing_skill_refs": true on the arm`)
      }
    }
    const r = { ...role(b, `arms[${String(i)}]`), enabled: b['enabled'] !== false, skills_dir, skills, missing_skill_refs: missing }
    if (c === 'NET') return { id: b['id'], instruction: NET_METHOD_INSTRUCTION, ...r }
    if (c === null || c === undefined) return { id: b['id'], instruction: null, ...r }
    if (typeof c !== 'string') return fail(`arms[${String(i)}].instruction: null, "NET" or a text`)
    return { id: b['id'], instruction: c, ...r }
  })
  if (new Set(arms.map((b) => b.id)).size !== arms.length || arms.length === 0) fail('arm identifiers missing or duplicated')
  const steps: StepTarget[] = Array.isArray(m['path'])
    ? (m['path'] as unknown[]).map((s, i) => {
        if (!isObj(s) || !Number.isInteger(s['period']) || (s['period'] as number) < 1 || (s['period'] as number) > 24) return fail(`path[${String(i)}].period outside 1..24`)
        const r = s['revision'] ?? 0
        if (!Number.isInteger(r) || (r as number) < 0 || (r as number) > 3) return fail(`path[${String(i)}].revision outside 0..3`)
        return { period: s['period'] as number, revision: r as number }
      })
    : defaultPath()
  steps.forEach((s, i) => {
    const prev = steps[i - 1]
    if (prev !== undefined && prev.period === s.period && prev.revision === s.revision) fail(`path[${String(i)}] identical to the previous step (empty step)`)
  })
  const count = Math.min(numOr(m['steps'], steps.length), steps.length)
  const dec = isObj(m['split']) ? m['split'] : {}
  const rec = isObj(m['acceptance']) ? m['acceptance'] : {}
  const inc = isObj(m['incidents']) ? m['incidents'] : {}
  const qa = isObj(m['qa']) ? m['qa'] : {}
  const so = isObj(m['probes']) ? m['probes'] : {}
  const se = isObj(m['session']) ? m['session'] : {}
  const ui = isObj(m['ui']) ? m['ui'] : {}
  const po = isObj(m['po']) ? m['po'] : {}
  const me = isObj(m['measure']) ? m['measure'] : {}
  const rq = isObj(m['request']) ? m['request'] : {}
  const sv = isObj(m['backup']) ? m['backup'] : {}
  if (m['model'] !== undefined || m['effort'] !== undefined) fail('top-level `model` / `effort` are not accepted: declare them per role (arms[], split, qa, probes)')
  const guard = guardOf(m['guard'], { max_turns: 400, max_usd: 40, max_minutes: 180 })
  // Default probes: the first step that reaches P6, P12, P18 and P24.
  const defaultProbes = [6, 12, 18, 24].map((p) => steps.findIndex((s) => s.period === p) + 1).filter((i) => i >= 1 && i <= count)
  const p = numOr(inc['probability'], 0.25)
  if (p < 0 || p > 1) fail('incidents.probability outside [0, 1]')
  return {
    id,
    root,
    database: strOr(m['database'], `sf_${id.replace(/-/g, '_')}`),
    arms: arms.filter((a) => a.enabled),
    disabled_arms: arms.filter((a) => !a.enabled),
    repetitions: Math.max(1, numOr(m['repetitions'], 1)),
    path: steps,
    steps: count,
    request: { include_clarifications: rq['include_clarifications'] === true },
    po: {
      ...role(po, 'po'),
      enabled: po['enabled'] !== false,
      max_questions_per_session: numOr(po['max_questions_per_session'], 5),
      max_questions_per_step: numOr(po['max_questions_per_step'], 20),
      guard: guardOf(po['guard'], { max_turns: 15, max_usd: 1, max_minutes: 4 }),
    },
    split: { ...role(dec, 'split'), enabled: dec['enabled'] !== false, max_tickets: Math.min(8, Math.max(1, numOr(dec['max_tickets'], 8))) },
    acceptance: { max_fix_turns: numOr(rec['max_fix_turns'], 3) },
    measure: {
      concurrency: Math.max(1, numOr(me['concurrency'], 1)),
      ui: ((): UiSampling => {
        const u = isObj(me['ui']) ? me['ui'] : {}
        // A key that is absent takes the default; an explicit null removes the limit ("ui": "all" removes them all).
        const lim = (k: keyof UiSampling): number | null => (me['ui'] === 'all' || u[k] === null ? null : typeof u[k] === 'number' ? Math.max(0, u[k] as number) : DEFAULT_UI_SAMPLING[k])
        return { max_steps_total: lim('max_steps_total'), max_steps_per_sequence: lim('max_steps_per_sequence'), max_steps_per_changed_sequence: lim('max_steps_per_changed_sequence'), old_clauses: lim('old_clauses') }
      })(),
    },
    incidents: { probability: p },
    qa: {
      enabled: qa['enabled'] !== false,
      every: Math.max(1, numOr(qa['every'], 1)),
      ...role(qa, 'qa'),
      guard: guardOf(qa['guard'], { max_turns: 80, max_usd: 5, max_minutes: 45 }),
    },
    probes: {
      ...role(so, 'probes'),
      steps: Array.isArray(so['steps']) ? (so['steps'] as unknown[]).filter((x): x is number => Number.isInteger(x)) : defaultProbes,
      max_fix_turns: numOr(so['max_fix_turns'], 10),
      max_usd: numOr(so['max_usd'], 60),
      next_ticket: so['next_ticket'] !== false,
    },
    guard,
    session: { pid_namespace: se['pid_namespace'] !== false, max_retries: numOr(se['max_retries'], 2) },
    ui: {
      oracle: strOr(ui['oracle'], 'auto'),
      stub_failures: Array.isArray(ui['stub_failures']) ? (ui['stub_failures'] as { clause: string; steps: number[]; arm?: string }[]) : [],
    },
    backup: { minutes: numOr(sv['minutes'], 30), repo: strOr(sv['repo'], null), remote: strOr(sv['remote'], null), branch: strOr(sv['branch'], 'sans-filet-data') },
    parallel: Math.max(1, numOr(m['parallel'], 1)),
    dry_run_expose_target: m['dry_run_expose_target'] === true,
    sha256: sha256(text),
  }
}

export const trajectoryId = (m: Manifest, arm: string, rep: number): string => `${m.id}|${arm}|rep${String(rep)}`
/** Pairing key: shared by the arms of one repetition (control and incident seeds). */
export const pairingKey = (m: Manifest, rep: number): string => `${m.id}|rep${String(rep)}`


const periodNum = (p: string | null): number | null => (p === null ? null : Number(p.slice(1)))
const CLAUSES: readonly PlatformClause[] = PLATFORM_CLAUSES_IN_FORCE
export const clauseById = (id: string): PlatformClause | undefined => CLAUSES.find((c) => c.id === id)

/** Clauses in force at period k (0: none). */
export function activeClauses(k: number): PlatformClause[] {
  if (k <= 0) return []
  return CLAUSES.filter((c) => (periodNum(c.enters) as number) <= k && (c.exits === null || (periodNum(c.exits) as number) > k))
}

const contractCache = new Map<number, Json>()
export function contractOf(k: number): Json {
  let c = contractCache.get(k)
  if (c === undefined) {
    c = contractEn(k)
    contractCache.set(k, c)
  }
  return c
}

export interface Route {
  readonly method: string
  readonly path: string
}

export function routesOf(k: number): Route[] {
  if (k <= 0) return []
  const paths = contractOf(k)['paths']
  const out: Route[] = []
  if (isObj(paths)) for (const [p, o] of Object.entries(paths)) if (isObj(o)) for (const m of Object.keys(o)) out.push({ method: m.toUpperCase(), path: p })
  return out
}

export function topicsOf(k: number): string[] {
  if (k <= 0) return []
  const t = contractOf(k)['x-bench-topics']
  return Array.isArray(t) ? t.map((x) => (isObj(x) && typeof x['nom'] === 'string' ? x['nom'] : JSON.stringify(x))) : []
}

export interface StepPlan {
  readonly index: number
  /** T01, T02...: the only number the candidate ever sees. */
  readonly key: string
  readonly type: StepType
  readonly target: StepTarget
  readonly previous: StepTarget | null
  readonly redesign: boolean
  /** Clauses entering for the first time on this path. */
  readonly added: readonly PlatformClause[]
  /** Clauses already seen on this path, gone since, that are in force again. */
  readonly restored: readonly PlatformClause[]
  /** Clauses leaving; `by`: the entering clause that replaces it, if any. */
  readonly leaving: readonly { readonly clause: PlatformClause; readonly by: string | null }[]
  readonly active: readonly PlatformClause[]
  readonly routes_added: readonly Route[]
  readonly routes_removed: readonly Route[]
  readonly topics_added: readonly string[]
  readonly topics_removed: readonly string[]
}

export const stepKey = (i: number): string => `T${String(i).padStart(2, '0')}`

export function planSteps(targets: readonly StepTarget[]): StepPlan[] {
  const out: StepPlan[] = []
  const seen = new Set<string>()
  let prev: StepTarget | null = null
  targets.forEach((target, i) => {
    const pk = prev?.period ?? 0
    const before = new Set(activeClauses(pk).map((c) => c.id))
    const active = activeClauses(target.period)
    const after = new Set(active.map((c) => c.id))
    const entering = active.filter((c) => !before.has(c.id))
    const added = entering.filter((c) => !seen.has(c.id))
    const restored = entering.filter((c) => seen.has(c.id))
    const leaving = activeClauses(pk)
      .filter((c) => !after.has(c.id))
      .map((c) => ({ clause: c, by: entering.find((e) => e.replaces === c.id)?.id ?? null }))
    const rk = (r: Route): string => `${r.method} ${r.path}`
    const ra = routesOf(target.period)
    const rb = routesOf(pk)
    const ta = topicsOf(target.period)
    const tb = topicsOf(pk)
    const redesign = prev !== null && prev.revision !== target.revision
    const type: StepType = prev === null ? 'initial' : target.period === pk ? 'redesign' : target.period === pk + 1 ? 'advance' : target.period > pk ? 'jump' : 'rollback'
    out.push({
      index: i + 1,
      key: stepKey(i + 1),
      type,
      target,
      previous: prev,
      redesign,
      added,
      restored,
      leaving,
      active,
      routes_added: ra.filter((r) => !rb.some((x) => rk(x) === rk(r))),
      routes_removed: rb.filter((r) => !ra.some((x) => rk(x) === rk(r))),
      topics_added: ta.filter((t) => !tb.includes(t)),
      topics_removed: tb.filter((t) => !ta.includes(t)),
    })
    for (const c of active) seen.add(c.id)
    prev = target
  })
  return out
}
