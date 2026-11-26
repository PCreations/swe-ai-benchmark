// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — T76, ADR-021 décision 5 : les BRAS d'un pilote, déclarés
// dans le manifeste `bench.pilot.manifest/1` par un champ ADDITIF :
//
//   arms: [ { arm: "A", configuration: "<id de configurations>", label?,
//             method_instruction: string | null } , ... ]
//
// Chaque bras est UNE configuration du manifeste ; `repetitions` donne le
// nombre de trajectoires par bras. `method_instruction` est le texte EXACT
// ajouté au prompt de chaque période du bras (`null` : aucune consigne). La
// seule différence entre les prompts de deux bras à une même période est donc
// cette consigne, séparée du prompt commun par une ligne vide.
//
// T91 (ADR-027 decision 4) : `test_hook: true` (booleen, absent = false)
// installe le hook de tests pour les sessions du bras (`./test-hook.ts`).
//
// T82 (ADR-024 decision 1) : chaque bras peut porter une BASE GELEE,
//
//   base: { archive: "<chemin d'une archive tar POSIX non compressee, sans
//           .git ; absolu, ou relatif au fichier manifeste>",
//           sha256: "<empreinte hexadecimale des octets de l'archive>" }
//
// et le manifeste une periode de depart `start_period` (1..24, defaut 1).
// L'empreinte de chaque archive est verifiee AVANT toute session
// (`verifyPilotArmBases`) ; un refus nomme le bras et les deux empreintes.
//
// Extension (22/11/2026, bras O de F-PLATFORM-NET) : chaque bras peut porter
// SON modele et SON effort,
//
//   model: { name: "<texte non vide>", effort: "low|medium|high|xhigh|max" }
//
// les deux champs exiges, aucun autre (meme liste d'efforts que `model.effort`
// du manifeste, T60). Absent : le `model` global du manifeste, comportement
// inchange. Present : la livraison et les corrections du bras sont lancees sous
// ce modele et cet effort (`armSessionModel`).
//
// T96 (ADR-028, garde-fou des bras Haiku) : chaque bras peut porter un
// GARDE-FOU par periode,
//
//   guardrail: { caps_file: "<chemin, absolu ou relatif au fichier manifeste>",
//                caps_sha256: "<sha256 hexadecimal des octets du fichier>",
//                max_corrections: <entier >= 0> }
//
// le fichier de plafonds etant `{ schema: "bench.guardrail.caps/1", periods:
// { "1": <dollars>, ... } }`. Il est lu, son empreinte verifiee et sa
// couverture des periodes jouees controlee AVANT toute session
// (`loadPilotArmGuardrails`). Absent : aucun garde-fou, comportement inchange.
// ─────────────────────────────────────────────────────────────────────────────
import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import * as fs from 'node:fs'
import * as path from 'node:path'

/** Les cinq niveaux d'effort (ADR-017:L17/L29), partages avec `model.effort` du manifeste. */
export const PILOT_EFFORT_LEVELS = ['low', 'medium', 'high', 'xhigh', 'max'] as const
export type PilotEffortLevel = (typeof PILOT_EFFORT_LEVELS)[number]

export function isPilotEffortLevel(v: unknown): v is PilotEffortLevel {
  return typeof v === 'string' && (PILOT_EFFORT_LEVELS as readonly string[]).includes(v)
}

/** Extension (bras O) : le modele et l'effort propres a un bras. */
export interface PilotArmModel {
  readonly name: string
  readonly effort: PilotEffortLevel
}

/** T82 : la base gelee d'un bras (archive resolue en chemin ABSOLU). */
export interface PilotArmBase {
  readonly archive: string
  readonly sha256: string
}

export interface PilotArm {
  readonly arm: string
  readonly configuration: string
  readonly label: string | null
  readonly method_instruction: string | null
  /** T82 : absente = depot de depart vide. */
  readonly base?: PilotArmBase
  /** T91 (ADR-027 decision 4) : `true` installe le hook de tests pour les
   *  sessions du bras (livraison et correction) ; absent ou `false` : aucun. */
  readonly test_hook: boolean
  /** Extension (bras O) : absent = le `model` global du manifeste. */
  readonly model?: PilotArmModel
  /** T96 : absent = aucun garde-fou. */
  readonly guardrail?: PilotArmGuardrail
}

/** T96 : le garde-fou declare d'un bras (fichier resolu en chemin ABSOLU). */
export interface PilotArmGuardrail {
  readonly caps_file: string
  readonly caps_sha256: string
  readonly max_corrections: number
}

/** T96 : schema du fichier de plafonds. */
export const GUARDRAIL_CAPS_SCHEMA = 'bench.guardrail.caps/1'

/** T96 : le garde-fou CHARGE d'un bras : plafond de cout de chaque periode ($) et plafond de corrections. */
export interface PilotArmGuardrailCaps {
  readonly arm: string
  readonly caps_file: string
  readonly periods: ReadonlyMap<number, number>
  readonly max_corrections: number
}

/** T82 : bornes de `start_period` (F-PLATFORM compte 24 periodes). */
export const START_PERIOD_MIN = 1
export const START_PERIOD_MAX = 24

/** Séparateur entre le prompt commun et la consigne de méthode (blancs seulement). */
export const METHOD_INSTRUCTION_SEPARATOR = '\n\n'

/**
 * Lit et valide `arms` : absent, aucun bras (`[]`). Sinon chaque entrée nomme
 * un bras distinct, une configuration DÉCLARÉE et distincte, et une consigne
 * texte ou `null`. Toute autre forme est refusée (avant tout appel).
 */
export function parsePilotArms(raw: unknown, configurations: readonly string[], manifestDir?: string): PilotArm[] {
  if (raw === undefined || raw === null) return []
  if (!Array.isArray(raw)) throw new Error('bench pilot-conduct refusé : `arms` doit être une liste')
  const arms: PilotArm[] = []
  for (const [i, entry] of raw.entries()) {
    if (entry === null || typeof entry !== 'object' || Array.isArray(entry)) {
      throw new Error(`bench pilot-conduct refusé : arms[${String(i)}] n'est pas un objet`)
    }
    const e = entry as Record<string, unknown>
    const arm = e['arm']
    const configuration = e['configuration']
    const label = e['label']
    const instruction = e['method_instruction']
    if (typeof arm !== 'string' || arm.trim() === '') throw new Error(`bench pilot-conduct refusé : arms[${String(i)}].arm absent`)
    if (typeof configuration !== 'string' || !configurations.includes(configuration)) {
      throw new Error(`bench pilot-conduct refusé : arms[${String(i)}].configuration=${JSON.stringify(configuration)} absente de configurations`)
    }
    if (instruction !== null && instruction !== undefined && typeof instruction !== 'string') {
      throw new Error(`bench pilot-conduct refusé : arms[${String(i)}].method_instruction doit être un texte ou null`)
    }
    if (label !== undefined && label !== null && typeof label !== 'string') {
      throw new Error(`bench pilot-conduct refusé : arms[${String(i)}].label doit être un texte`)
    }
    if (arms.some((a) => a.arm === arm)) throw new Error(`bench pilot-conduct refusé : bras ${JSON.stringify(arm)} déclaré deux fois`)
    if (arms.some((a) => a.configuration === configuration)) {
      throw new Error(`bench pilot-conduct refusé : configuration ${JSON.stringify(configuration)} affectée à deux bras`)
    }
    const testHook = e['test_hook']
    if (testHook !== undefined && testHook !== null && typeof testHook !== 'boolean') {
      throw new Error(`bench pilot-conduct refusé : arms[${String(i)}].test_hook doit être un booléen`)
    }
    const base = parseArmBase(e['base'], i, arm, manifestDir)
    const model = parseArmModel(e['model'], i, arm)
    const guardrail = parseArmGuardrail(e['guardrail'], i, arm, manifestDir)
    arms.push({
      arm,
      configuration,
      label: typeof label === 'string' ? label : null,
      method_instruction: typeof instruction === 'string' && instruction.trim() !== '' ? instruction : null,
      test_hook: testHook === true,
      ...(base === null ? {} : { base }),
      ...(model === null ? {} : { model }),
      ...(guardrail === null ? {} : { guardrail }),
    })
  }
  return arms
}

/**
 * Extension (bras O) : `arms[i].model` — absent ou null : le modele global.
 * Sinon EXACTEMENT { name, effort } : `name` texte non vide, `effort` l'un des
 * cinq niveaux ; tout autre champ, type ou valeur est refuse, avant toute
 * ecriture et toute session.
 */
function parseArmModel(raw: unknown, i: number, arm: string): PilotArmModel | null {
  if (raw === undefined || raw === null) return null
  const where = `arms[${String(i)}].model (bras ${JSON.stringify(arm)})`
  if (typeof raw !== 'object' || Array.isArray(raw)) {
    throw new Error(`bench pilot-conduct refusé : ${where} doit être un objet { name, effort } (reçu ${JSON.stringify(raw)})`)
  }
  const m = raw as Record<string, unknown>
  const unknownKeys = Object.keys(m).filter((k) => k !== 'name' && k !== 'effort')
  if (unknownKeys.length > 0) {
    throw new Error(`bench pilot-conduct refusé : ${where} : champ(s) inconnu(s) ${JSON.stringify(unknownKeys)} — seuls name et effort sont admis`)
  }
  const name = m['name']
  if (typeof name !== 'string' || name.trim() === '') {
    throw new Error(`bench pilot-conduct refusé : ${where}.name=${JSON.stringify(name)} doit être un texte non vide`)
  }
  const effort = m['effort']
  if (!isPilotEffortLevel(effort)) {
    throw new Error(
      `bench pilot-conduct refusé : ${where}.effort=${JSON.stringify(effort)} hors de ${PILOT_EFFORT_LEVELS.join('|')} ` +
        '(ADR-017:L17/L31 — refusé avant toute invocation de la CLI claude et avant toute écriture en base)',
    )
  }
  return { name, effort }
}

/**
 * Extension (bras O) : le modele et l'effort EFFECTIFS des sessions d'un bras
 * (livraison et corrections) — ceux du bras s'il en porte, sinon ceux du
 * manifeste, rendus tels quels (comportement inchange).
 */
export function armSessionModel<E extends string>(
  arm: PilotArm | null,
  manifestModel: string,
  manifestEffort: E | undefined,
): { readonly model: string; readonly effort: E | PilotEffortLevel | undefined } {
  if (arm?.model === undefined) return { model: manifestModel, effort: manifestEffort }
  return { model: arm.model.name, effort: arm.model.effort }
}

/**
 * T96 : `arms[i].guardrail` — absent ou null : aucun garde-fou. Sinon
 * EXACTEMENT { caps_file, caps_sha256, max_corrections } ; tout autre champ,
 * type ou valeur est refuse, avant toute ecriture et toute session.
 */
function parseArmGuardrail(raw: unknown, i: number, arm: string, manifestDir: string | undefined): PilotArmGuardrail | null {
  if (raw === undefined || raw === null) return null
  const where = `arms[${String(i)}].guardrail (bras ${JSON.stringify(arm)})`
  if (typeof raw !== 'object' || Array.isArray(raw)) {
    throw new Error(`bench pilot-conduct refusé : ${where} doit être un objet { caps_file, caps_sha256, max_corrections }`)
  }
  const g = raw as Record<string, unknown>
  const unknownKeys = Object.keys(g).filter((k) => k !== 'caps_file' && k !== 'caps_sha256' && k !== 'max_corrections')
  if (unknownKeys.length > 0) {
    throw new Error(`bench pilot-conduct refusé : ${where} : champ(s) inconnu(s) ${JSON.stringify(unknownKeys)} — seuls caps_file, caps_sha256 et max_corrections sont admis`)
  }
  const file = g['caps_file']
  if (typeof file !== 'string' || file.trim() === '') throw new Error(`bench pilot-conduct refusé : ${where}.caps_file absent`)
  const sha = g['caps_sha256']
  if (typeof sha !== 'string' || !/^[0-9a-fA-F]{64}$/.test(sha.trim())) {
    throw new Error(`bench pilot-conduct refusé : ${where}.caps_sha256=${JSON.stringify(sha)} n'est pas une empreinte sha256 hexadécimale`)
  }
  const max = g['max_corrections']
  if (typeof max !== 'number' || !Number.isInteger(max) || max < 0) {
    throw new Error(`bench pilot-conduct refusé : ${where}.max_corrections=${JSON.stringify(max)} doit être un entier >= 0`)
  }
  const resolved = path.isAbsolute(file) ? file : path.resolve(manifestDir ?? process.cwd(), file)
  return { caps_file: resolved, caps_sha256: sha.trim().toLowerCase(), max_corrections: max }
}

/**
 * T96 (ADR-028 A3) : charge, AVANT toute session, le fichier de plafonds de
 * chaque bras a garde-fou : fichier lisible, empreinte egale a `caps_sha256`,
 * schema `bench.guardrail.caps/1`, un plafond fini >= 0 pour CHAQUE periode
 * jouee (`firstPeriod` a `lastPeriod`) ; des periodes en plus sont admises.
 * Un refus nomme le bras, le fichier et, selon le cas, les deux empreintes ou
 * la periode manquante. Rend les plafonds charges, par bras.
 */
export function loadPilotArmGuardrails(
  arms: readonly PilotArm[],
  firstPeriod: number,
  lastPeriod: number,
): Map<string, PilotArmGuardrailCaps> {
  const out = new Map<string, PilotArmGuardrailCaps>()
  for (const a of arms) {
    const g = a.guardrail
    if (g === undefined) continue
    const who = `bras ${JSON.stringify(a.arm)}`
    let bytes: Buffer
    try {
      bytes = fs.readFileSync(g.caps_file)
    } catch (e) {
      throw new Error(
        `bench pilot-conduct refusé : ${who} : fichier de plafonds ${g.caps_file} illisible (${(e as Error).message}) — aucune session lancée`,
      )
    }
    const actual = createHash('sha256').update(bytes).digest('hex')
    if (actual !== g.caps_sha256) {
      throw new Error(
        `bench pilot-conduct refusé : ${who} : le fichier de plafonds ${g.caps_file} a l'empreinte sha256 ${actual}, ` +
          `le manifeste déclare ${g.caps_sha256} — aucune session lancée`,
      )
    }
    let doc: unknown
    try {
      doc = JSON.parse(bytes.toString('utf8'))
    } catch (e) {
      throw new Error(`bench pilot-conduct refusé : ${who} : fichier de plafonds ${g.caps_file} illisible (JSON invalide : ${(e as Error).message})`)
    }
    const d = doc !== null && typeof doc === 'object' && !Array.isArray(doc) ? (doc as Record<string, unknown>) : null
    if (d === null || d['schema'] !== GUARDRAIL_CAPS_SCHEMA) {
      throw new Error(
        `bench pilot-conduct refusé : ${who} : fichier de plafonds ${g.caps_file} : schema ${JSON.stringify(d?.['schema'])}, attendu ${GUARDRAIL_CAPS_SCHEMA}`,
      )
    }
    const raw = d['periods']
    if (raw === null || typeof raw !== 'object' || Array.isArray(raw)) {
      throw new Error(`bench pilot-conduct refusé : ${who} : fichier de plafonds ${g.caps_file} : periods doit être un objet { "<période>": <dollars> }`)
    }
    const periods = new Map<number, number>()
    for (const [k, v] of Object.entries(raw as Record<string, unknown>)) {
      if (!/^[1-9]\d*$/.test(k)) {
        throw new Error(`bench pilot-conduct refusé : ${who} : fichier de plafonds ${g.caps_file} : clé de période ${JSON.stringify(k)} invalide (texte décimal attendu)`)
      }
      if (typeof v !== 'number' || !Number.isFinite(v) || v < 0) {
        throw new Error(`bench pilot-conduct refusé : ${who} : fichier de plafonds ${g.caps_file} : periods["${k}"]=${JSON.stringify(v)} doit être un montant en dollars >= 0`)
      }
      periods.set(Number(k), v)
    }
    for (let n = firstPeriod; n <= lastPeriod; n += 1) {
      if (!periods.has(n)) {
        throw new Error(
          `bench pilot-conduct refusé : ${who} : le fichier de plafonds ${g.caps_file} ne couvre pas la période ${String(n)} ` +
            `(periods["${String(n)}"] absent ; périodes jouées ${String(firstPeriod)} à ${String(lastPeriod)}) — aucune session lancée`,
        )
      }
    }
    out.set(a.arm, { arm: a.arm, caps_file: g.caps_file, periods, max_corrections: g.max_corrections })
  }
  return out
}

/** T82 : `arms[i].base` — absent ou null : aucune base. */
function parseArmBase(raw: unknown, i: number, arm: string, manifestDir: string | undefined): PilotArmBase | null {
  if (raw === undefined || raw === null) return null
  const where = `arms[${String(i)}].base (bras ${JSON.stringify(arm)})`
  if (typeof raw !== 'object' || Array.isArray(raw)) throw new Error(`bench pilot-conduct refusé : ${where} doit être un objet { archive, sha256 }`)
  const b = raw as Record<string, unknown>
  const archive = b['archive']
  const sha256 = b['sha256']
  if (typeof archive !== 'string' || archive.trim() === '') throw new Error(`bench pilot-conduct refusé : ${where}.archive absent`)
  if (typeof sha256 !== 'string' || !/^[0-9a-fA-F]{64}$/.test(sha256.trim())) {
    throw new Error(`bench pilot-conduct refusé : ${where}.sha256=${JSON.stringify(sha256)} n'est pas une empreinte sha256 hexadécimale`)
  }
  const resolved = path.isAbsolute(archive) ? archive : path.resolve(manifestDir ?? process.cwd(), archive)
  return { archive: resolved, sha256: sha256.trim().toLowerCase() }
}

/**
 * T82 : `start_period` du manifeste — absent : 1. Entier de 1 a 24, au plus
 * `periods_per_trajectory` (la DERNIERE periode, que `start_period` ne deplace
 * pas). Au-dela de 1, chaque bras doit porter une base, et il faut des bras.
 */
export function parseStartPeriod(raw: unknown, periodsPerTrajectory: number, arms: readonly PilotArm[]): number {
  if (raw === undefined || raw === null) return 1
  if (typeof raw !== 'number' || !Number.isInteger(raw) || raw < START_PERIOD_MIN || raw > START_PERIOD_MAX) {
    throw new Error(
      `bench pilot-conduct refusé : start_period=${JSON.stringify(raw)} doit être un entier de ${String(START_PERIOD_MIN)} à ${String(START_PERIOD_MAX)}`,
    )
  }
  if (raw > periodsPerTrajectory) {
    throw new Error(
      `bench pilot-conduct refusé : start_period=${String(raw)} au-delà de periods_per_trajectory=${String(periodsPerTrajectory)} (dernière période)`,
    )
  }
  if (raw > 1) {
    if (arms.length === 0) throw new Error(`bench pilot-conduct refusé : start_period=${String(raw)} exige des bras (arms) portant chacun une base`)
    const sans = arms.filter((a) => a.base === undefined).map((a) => a.arm)
    if (sans.length > 0) {
      throw new Error(`bench pilot-conduct refusé : start_period=${String(raw)} exige une base sur chaque bras ; sans base : ${JSON.stringify(sans)}`)
    }
  }
  return raw
}

/** sha256 (hex) des octets d'un fichier. */
export function sha256OfFile(file: string): string {
  return createHash('sha256').update(fs.readFileSync(file)).digest('hex')
}

/**
 * T82 (ADR-024 A2) : verifie, AVANT toute session, que l'archive de la base de
 * chaque bras a l'empreinte declaree. Le refus nomme le bras, l'empreinte
 * declaree et l'empreinte reelle de l'archive.
 */
export function verifyPilotArmBases(arms: readonly PilotArm[]): void {
  for (const a of arms) {
    if (a.base === undefined) continue
    let actual: string
    try {
      actual = sha256OfFile(a.base.archive)
    } catch (e) {
      throw new Error(
        `bench pilot-conduct refusé : bras ${JSON.stringify(a.arm)} : archive de base ${a.base.archive} illisible (${(e as Error).message})`,
      )
    }
    if (actual !== a.base.sha256) {
      throw new Error(
        `bench pilot-conduct refusé : bras ${JSON.stringify(a.arm)} : l'archive de base ${a.base.archive} a l'empreinte sha256 ${actual}, ` +
          `le manifeste déclare ${a.base.sha256} — aucune session lancée`,
      )
    }
  }
}

export function armOfConfiguration(arms: readonly PilotArm[], configurationId: string): PilotArm | null {
  return arms.find((a) => a.configuration === configurationId) ?? null
}

/** Le prompt d'un bras : le prompt commun, puis, s'il y en a une, la consigne de méthode mot pour mot. */
export function withMethodInstruction(prompt: string, instruction: string | null | undefined): string {
  if (instruction === null || instruction === undefined || instruction.trim() === '') return prompt
  return `${prompt}${METHOD_INSTRUCTION_SEPARATOR}${instruction}`
}

/**
 * Le couple (référence, traitement) du rapport de coût : le bras `A` et le
 * bras `B` s'ils sont déclarés, sinon les deux premiers bras ; `null` s'il y a
 * moins de deux bras.
 */
export function comparedArms(arms: readonly PilotArm[]): { readonly reference: PilotArm; readonly treatment: PilotArm } | null {
  if (arms.length < 2) return null
  const a = arms.find((x) => x.arm === 'A')
  const b = arms.find((x) => x.arm === 'B')
  if (a !== undefined && b !== undefined) return { reference: a, treatment: b }
  return { reference: arms[0] as PilotArm, treatment: arms[1] as PilotArm }
}

/**
 * T82 : extrait l'archive tar (POSIX, non compressee) d'une base dans `dir`
 * (existant). Toute entree `.git` est ignoree ; proprietaires non conserves.
 */
export function extractBaseArchive(archive: string, dir: string): void {
  execFileSync('tar', ['-x', '-f', archive, '-C', dir, '--no-same-owner', '--exclude=.git'], {
    stdio: ['ignore', 'ignore', 'pipe'],
  })
}

/**
 * T82 (ADR-024 decision 1) -- restaure l'espace (depot git) d'une trajectoire
 * depuis l'archive de la base de son bras : tout ce qui n'est pas `.git` est
 * retire, l'archive est extraite puis commise -- les fichiers de la base sont
 * alors exactement les fichiers SUIVIS de l'espace. Appelee seulement pour une
 * trajectoire SANS session persistee.
 */
export function restoreWorkspaceFromBase(dir: string, archive: string): void {
  for (const entry of fs.readdirSync(dir)) {
    if (entry === '.git') continue
    fs.rmSync(path.join(dir, entry), { recursive: true, force: true })
  }
  extractBaseArchive(archive, dir)
  const env = { ...process.env }
  for (const k of ['GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR']) delete env[k]
  const run = (args: readonly string[]): void => {
    execFileSync('git', [...args], { cwd: dir, env, stdio: ['ignore', 'ignore', 'pipe'] })
  }
  run(['add', '-A'])
  run(['-c', 'user.email=bench-candidate@bench.test', '-c', 'user.name=bench-candidate', 'commit', '--quiet', '--allow-empty', '-m', 'bench base'])
}
