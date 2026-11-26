// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — l'orchestrateur `bench pilot-conduct` (T46, ADR-007
// L157-L163) : conduit CHAQUE trajectoire compilée d'un manifeste de pilote
// (T39, même format `bench.pilot.manifest/1`), PÉRIODE PAR PÉRIODE, à travers
// `runPeriodOnce` (T23/T45, `./run-period.js`) — jamais une simple boucle
// au-dessus de `run-period` (ADR-007, « Arbitrage ») : chaque trajectoire
// compilée reçoit sa PROPRE identité (`trajectory_key`, dérivée ici, jamais
// fournie par l'appelant) et son PROPRE scénario/configuration (T45), sous une
// identité de CAMPAGNE supérieure (`--campaign-id` de CETTE commande) que
// `run-period` ne connaît pas (ADR-007, L59-L61 : `campaign` écrit
// `trajectories`, `run-period` écrit `bench_run_period_trajectories` — deux
// schémas disjoints que T46 relie, sans en détourner aucun).
//
// CE QUE CE FICHIER AJOUTE À CÔTÉ DE `run-period` : DEUX TABLES PROPRES, DANS
// LE MÊME POSTGRESQL (`--postgres-database`), par le même mécanisme `psql`
// direct que `./run-period.ts` emploie pour les siennes (`bench_run_period_
// trajectories`, `bench_checkpoint_manifests`) — jamais une migration du
// schéma central (`@bench/storage`), qui n'a aucune raison de connaître
// l'identité de campagne de T46 :
//
//   bench_pilot_conduct_trajectories  la COMPILATION du manifeste, PERSISTÉE
//                                     une fois par trajectoire sous cette
//                                     campagne (idempotent, ON CONFLICT DO
//                                     NOTHING) — relue, jamais recompilée, à
//                                     chaque invocation suivante (A5).
//   bench_pilot_conduct_periods       une ligne par période RÉELLEMENT
//                                     persistée pour cette campagne, portant
//                                     les `model_call_id` réglés par
//                                     `@bench/gateway` (T44/T17) pour cette
//                                     période — la base du rapport de tokens
//                                     (A3).
//
// LE MODÈLE APPELÉ, PAR PÉRIODE. `run-period` (T23) n'appelle jamais
// `@bench/gateway` : il assemble une période métier (PostgreSQL + S3), sans
// aucun appel modèle facturé. T46 (ADR-007 L159 : « rapport de fin en tokens
// par modèle et par catégorie ») a besoin d'un appel modèle RÉELLEMENT réglé
// par période, pour que `token_report` agrège autre chose qu'un décompte
// inventé : ce fichier dispatche donc, EN PLUS de `runPeriodOnce`, un appel au
// fournisseur factice (`@bench/gateway`, T44/T17) par période réellement
// persistée, sous un budget RÉEL (`@bench/billing`, T16) qui porte le
// plafond — ou l'enveloppe large substituée à `unbounded: true` ci-dessous —
// déclaré par le manifeste (A4).
//
// `budget.unbounded` (ADR-007 L159/L161, TROISIÈME forme du prérequis
// `budget`, AJOUTÉE par cette tâche à celles déjà fixées par T39 — cahier
// §E/L501, `acceptance/T39.spec.ts` II.2 : `{ cap_micro_usd }` plafonné,
// `{}` absent/refusé). Aucune notion de plafond illimité n'existe dans
// `@bench/billing` (T16, cahier L291-L298) — et l'étendre pour une ABSENCE de
// contrainte aurait touché un paquet hors des `source_paths` de T46
// (`verification/tasks.extensions.json#T46`) pour un comportement qu'une
// enveloppe assez large produit déjà, sans ambiguïté, pour tout manifeste de
// cette échelle : `UNBOUNDED_BUDGET_LIMIT_MICRO_USD` ci-dessous.
// ─────────────────────────────────────────────────────────────────────────────
import { execFileSync } from 'node:child_process'
import { psqlArgsFor, psqlInputFor } from './psql-args.js'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'

import { openBudget, reserveBudget } from '@bench/billing'
import { applyMigrations, closeStore, openStore } from '@bench/storage'
import { createFakeProvider, dispatchModelCall, getModelCall } from '@bench/gateway'
import type { ModelCallRecord } from '@bench/gateway'

import { runPeriodOnce } from './run-period.js'
import {
  aggregateClaudeCliUsage,
  countClaudeCliPeriods,
  readPersistedClaudeCliSessions,
  runPeriodOnceClaudeCli,
} from './run-period-claude-cli.js'
import { candidateControlReport, controlCandidateCommitOnce } from './candidate-control-period.js'
import { controlFLongPilotPeriod, fLongPilotReport, F_LONG_PERIOD_COUNT, F_LONG_SCENARIO_ID } from './f-long-pilot.js'
import { F_PLATFORM_PERIOD_COUNT, F_PLATFORM_SCENARIO_ID } from './f-platform-pilot.js'
import { controlFPlatformPilotPeriod, fPlatformPilotReport, hasFPlatformPilotPeriod } from './f-platform-pilot-run.js'
import {
  armOfConfiguration,
  armSessionModel,
  loadPilotArmGuardrails,
  parsePilotArms,
  parseStartPeriod,
  PILOT_EFFORT_LEVELS,
  verifyPilotArmBases,
  type PilotArm,
  type PilotArmGuardrailCaps,
} from './pilot-arms.js'
import { assertPlatformSourceCalibrated } from './f-platform-calibration.js'
import { backgroundFrozenRootDir, readFrozenBackgroundFlows, resolveBackgroundBundle, verifyBackgroundBundle } from './f-platform-background.js'
import { PSQL_MAX_BUFFER } from './psql-buffer.js'
import { fPlatformXlReport, parseXlCells, type XlCells } from './f-platform-xl-report.js'
import { lastQaGateTurnCommit, runFPlatformQaGate, type QaGateDelivery, type QaGateGuardrailStop } from './f-platform-qa-gate.js'
import { GUARDRAIL_STOPS_DDL, GUARDRAIL_STOPS_TABLE } from './f-platform-net-report.js'
import { repetitionOfTrajectory } from './f-platform-pilot-run.js'
import { fPlatformQaReport } from './f-platform-qa-report.js'
import { fPlatformXlQaReport } from './f-platform-xl-qa-report.js'
import {
  campaignRunCompletedSql,
  campaignRunStartedSql,
  provisionTrajectoryService,
  sweepOrphanTrajectoryServices,
  trajectoryServiceName,
  type TrajectoryService,
} from './candidate-service.js'

type Json = Record<string, unknown>

/* ══════════════════════ manifeste `bench.pilot.manifest/1`, étendu (II) ═══ */

interface ConductManifestGroup {
  readonly source_parent_project_id: string
  readonly source_scenario_id: string
  readonly clone_instance_ids: readonly string[]
}

interface ConductManifestBudget {
  readonly cap_micro_usd?: string
  /** AJOUTÉ par T46 (ADR-007 L159/L161) : budget déclaré SANS plafond — un
   *  troisième prérequis valide, distinct de `{}` (absent, toujours refusé). */
  readonly unbounded?: boolean
}

interface ConductManifest {
  readonly schema?: string
  readonly corpus?: { readonly groups?: readonly ConductManifestGroup[] }
  /** `effort` AJOUTE par T60 (ADR-017:L28) -- optionnel, additif : absent, le
   *  comportement de T39/T46/T49 est inchange. */
  readonly model?: { readonly name?: string; readonly effort?: string }
  readonly price?: { readonly tariff_micro_usd?: string }
  readonly exposure?: { readonly predefined?: boolean; readonly value?: string }
  readonly budget?: ConductManifestBudget
  readonly configurations?: readonly string[]
  readonly repetitions?: number
  readonly periods_per_trajectory?: number
  /** AJOUTE par T76 (ADR-021 decision 5) -- optionnel, additif : les bras du
   *  pilote, une configuration chacun, avec leur consigne de methode
   *  (`./pilot-arms.ts`). Absent : aucun bras, prompts inchanges. */
  readonly arms?: unknown
  /** AJOUTE par T76 -- optionnel : nombre maximal de tirages du
   *  reechantillonnage apparie (T33) et graine des tirages pseudo-aleatoires. */
  readonly resampling?: { readonly max_draws?: number; readonly seed?: string }
  /** AJOUTE par T82 (ADR-024 decision 1) -- optionnel, additif : periode de
   *  depart des trajectoires (1..24, defaut 1). `periods_per_trajectory` reste
   *  la DERNIERE periode. Au-dela de 1, chaque bras porte une `base`. */
  readonly start_period?: unknown
  /** AJOUTE par T83 (ADR-024 decision 2) -- optionnel, additif : chemin du
   *  paquet de fond (relatif a la racine du banc, ou absolu). Present : a
   *  chaque periode F-PLATFORM, `docs/modules/` est reecrit depuis le paquet,
   *  `docs/spec.md` y renvoie, et chaque flux de fond gele est rejoue contre
   *  le candidat apres la notation (colonne `background`). Absent : rien ne
   *  change. */
  readonly background?: unknown
  /** AJOUTE par T85 (ADR-024, experience F-PLATFORM-XL) -- optionnel, additif :
   *  `{ A_Qplus, A_Qminus, B_Qplus }`, chaque valeur nommant un bras de `arms`
   *  (`./f-platform-xl-report.ts`). Present : le rapport porte `xl_analysis`. */
  readonly xl_cells?: unknown
  /** AJOUTE par T86 (ADR-025) -- optionnel, additif : `true` active la porte
   *  de QA bloquante de chaque periode F-PLATFORM (`./f-platform-qa-gate.ts`).
   *  Absent ou `false` : une session par periode, comportement inchange. */
  readonly qa_gate?: unknown
  /** AJOUTE par T94 (ADR-027 decision 1) -- optionnel, additif : `true`
   *  conduit les trajectoires F-PLATFORM en F-PLATFORM-NET (service REST,
   *  PostgreSQL, Kafka ; porte et note en boite noire). Exige `qa_gate: true`,
   *  `--provider claude-cli` et un espace vierge a P1. */
  readonly net?: unknown
}

/** T94 : `net` valide AVANT toute ecriture et toute session (booleen, ou absent). */
function parseNet(raw: unknown): boolean {
  if (raw === undefined || raw === null) return false
  if (typeof raw !== 'boolean') {
    throw new Error(`bench pilot-conduct refusé : net=${JSON.stringify(raw)} doit etre un booleen (ADR-027)`)
  }
  return raw
}

/** T86 : `qa_gate` valide AVANT toute ecriture et toute session (booleen, ou absent). */
function parseQaGate(raw: unknown): boolean {
  if (raw === undefined || raw === null) return false
  if (typeof raw !== 'boolean') {
    throw new Error(`bench pilot-conduct refusé : qa_gate=${JSON.stringify(raw)} doit etre un booleen (ADR-025)`)
  }
  return raw
}

/** T86 : ce qu'il faut a la porte de QA pour lancer une session de correction.
 *  `model`/`effort` sont ceux du MANIFESTE ; un bras qui porte les siens les
 *  remplace pour ses corrections (`armSessionModel`, extension bras O). */
interface QaGateContext {
  readonly model: string
  readonly effort: string | undefined
  readonly candidateWorkspaceRoot: string
  /** T94 : service provisionne de chaque trajectoire F-PLATFORM-NET (null hors `net`). */
  readonly netServices: ReadonlyMap<string, TrajectoryService> | null
  /** T96 : la campagne (marque d'arret) et les garde-fous charges, par bras (vide : aucun). */
  readonly campaignId: string
  readonly guardrails: ReadonlyMap<string, PilotArmGuardrailCaps>
}

/* ═══════════════════════════════ T96 : marques d'arret du garde-fou ═══ */

/** T96 : la trajectoire porte-t-elle une marque d'arret dans cette campagne ? */
function hasGuardrailStop(db: string, campaignId: string, trajectoryKey: string): boolean {
  const present = runPsql(db, `SELECT to_regclass(${sqlLit(GUARDRAIL_STOPS_TABLE)}) IS NOT NULL`).trim()
  if (present !== 't') return false
  const n = runPsql(
    db,
    `SELECT COUNT(*) FROM ${GUARDRAIL_STOPS_TABLE} WHERE campaign_id = ${sqlLit(campaignId)} AND trajectory_key = ${sqlLit(trajectoryKey)}`,
  ).trim()
  return Number(n) > 0
}

/** T96 : persiste la marque d'arret d'une trajectoire (une par trajectoire, idempotent). */
function persistGuardrailStop(
  db: string,
  campaignId: string,
  plan: ConductTrajectoryPlan,
  arm: string,
  periodIndex: number,
  stop: QaGateGuardrailStop,
): void {
  const repetition = repetitionOfTrajectory(plan.trajectory_key)
  if (repetition === null) throw new Error(`bench pilot-conduct : garde-fou — répétition introuvable pour ${plan.trajectory_key}`)
  runPsql(db, GUARDRAIL_STOPS_DDL)
  runPsql(
    db,
    `INSERT INTO ${GUARDRAIL_STOPS_TABLE}(campaign_id, trajectory_key, arm, repetition, period_index, cap, cost_usd, corrections)
       VALUES (${sqlLit(campaignId)}, ${sqlLit(plan.trajectory_key)}, ${sqlLit(arm)}, ${String(repetition)}, ${String(periodIndex)},
               ${sqlLit(stop.cap)}, ${String(stop.cost_usd)}, ${String(stop.corrections)})
     ON CONFLICT (campaign_id, trajectory_key) DO NOTHING`,
  )
  process.stderr.write(
    `bench pilot-conduct : garde-fou — ${plan.trajectory_key} (bras ${arm}) arrêtée à la période ${String(periodIndex)}, plafond ${stop.cap} ` +
      `(coût de la période ${stop.cost_usd.toFixed(6)} $, ${String(stop.corrections)} correction(s)) ; périodes suivantes non jouées\n`,
  )
}

/** T94 : le service F-PLATFORM-NET d'une trajectoire, ou undefined hors `net`. */
function netServiceOf(ctx: QaGateContext | null, trajectoryKey: string): TrajectoryService | undefined {
  if (ctx === null || ctx.netServices === null) return undefined
  const s = ctx.netServices.get(trajectoryKey)
  if (s === undefined) throw new Error(`bench pilot-conduct : trajectoire F-PLATFORM-NET ${trajectoryKey} sans service provisionne`)
  return s
}

/** T83 : le fond d'une campagne -- paquet et racine gelee (chemins absolus). */
interface ConductBackground {
  readonly bundle: string
  readonly flowsRoot: string
}

/**
 * T83 : `background` valide AVANT toute ecriture et toute session -- paquet
 * lisible (catalogue et documentation de chaque module) et racine gelee
 * conforme a son MANIFEST.json (chaque fichier, son sha256). Refus nomme sinon.
 */
function parseConductBackground(raw: unknown): ConductBackground | null {
  if (raw === undefined || raw === null) return null
  if (typeof raw !== 'string' || raw.trim() === '') {
    throw new Error(`bench pilot-conduct refusé : background=${JSON.stringify(raw)} doit etre le chemin d'un paquet de fond`)
  }
  const bundle = resolveBackgroundBundle(raw)
  try {
    verifyBackgroundBundle(bundle)
  } catch (e) {
    throw new Error(`bench pilot-conduct refusé : background ${raw} : ${e instanceof Error ? e.message : String(e)}`)
  }
  const flowsRoot = backgroundFrozenRootDir()
  try {
    readFrozenBackgroundFlows(flowsRoot)
  } catch (e) {
    throw new Error(`bench pilot-conduct refusé : background ${raw} : ${e instanceof Error ? e.message : String(e)}`)
  }
  return { bundle, flowsRoot }
}

/** T82 : repertoire du fichier manifeste (les archives de base relatives s'y resolvent). */
function manifestDirOf(manifestPath: string): string {
  return path.dirname(path.isAbsolute(manifestPath) ? manifestPath : path.resolve(process.cwd(), manifestPath))
}

function loadConductManifest(manifestPath: string): ConductManifest {
  const absPath = path.isAbsolute(manifestPath) ? manifestPath : path.resolve(process.cwd(), manifestPath)
  const raw = fs.readFileSync(absPath, 'utf8')
  return JSON.parse(raw) as ConductManifest
}

/** Les cinq prérequis (même ordre, même vocabulaire que T39 — `acceptance/
 *  T39.spec.ts` II.2, `missingPilotPrerequisites`, `./pilot.ts`). */
export const PILOT_CONDUCT_PREREQUISITES = ['model', 'price', 'corpus', 'exposure', 'budget'] as const

/** Un prérequis est ABSENT si son objet est `{}` — vide ou absent (même règle
 *  que T39). `{ unbounded: true }` n'est PAS vide : c'est la forme AJOUTÉE par
 *  cette tâche, jamais confondue avec l'absence (verification/mutants/T46.json,
 *  M4 — c'est exactement la perturbation INVERSE que ce fichier doit éviter). */
function isEmptyPrerequisite(o: object | undefined): boolean {
  return o === undefined || o === null || Object.keys(o).length === 0
}

function missingConductPrerequisites(manifest: ConductManifest): string[] {
  const missing: string[] = []
  if (isEmptyPrerequisite(manifest.model)) missing.push('model')
  if (isEmptyPrerequisite(manifest.price)) missing.push('price')
  const groups = manifest.corpus?.groups ?? []
  if (groups.length === 0) missing.push('corpus')
  if (isEmptyPrerequisite(manifest.exposure)) missing.push('exposure')
  if (isEmptyPrerequisite(manifest.budget)) missing.push('budget')
  return missing
}

/* ══════════════════════ T60 (ADR-017) : effort de raisonnement ═══════════ */

/** Les cinq niveaux, littéralement (ADR-017:L17/L29) -- jamais une sixième
 *  valeur, jamais un synonyme. */
const EFFORT_LEVELS = PILOT_EFFORT_LEVELS
type EffortLevel = (typeof EFFORT_LEVELS)[number]

function isEffortLevel(v: string): v is EffortLevel {
  return (EFFORT_LEVELS as readonly string[]).includes(v)
}

/**
 * `model.effort` (ADR-017:L28) : `undefined` quand le manifeste ne le porte
 * pas (rendu tel quel -- AUCUN drapeau ne sera transmis). Une valeur HORS de
 * `EFFORT_LEVELS` est refusée ICI, AVANT toute invocation de la CLI `claude`
 * et AVANT toute écriture en base (ADR-017:L31-32) -- cette fonction est
 * appelée au tout début de `conductPilot`, avant `ensureConductTables` et
 * avant toute connexion PostgreSQL ou appel au fournisseur.
 */
function validatedManifestEffort(manifest: ConductManifest): EffortLevel | undefined {
  const effort = manifest.model?.effort
  if (effort === undefined) return undefined
  if (!isEffortLevel(effort)) {
    throw new Error(
      `bench pilot-conduct refusé : model.effort=${JSON.stringify(effort)} hors de low|medium|high|xhigh|max ` +
        '(ADR-017:L17/L31 — refusé avant toute invocation de la CLI claude et avant toute écriture en base)',
    )
  }
  return effort
}

function trajectoryCount(manifest: ConductManifest): number {
  const groups = manifest.corpus?.groups ?? []
  const clones = groups.reduce((acc, g) => acc + (g.clone_instance_ids?.length ?? 0), 0)
  const configCount = manifest.configurations?.length ?? 0
  const repetitions = manifest.repetitions ?? 0
  return clones * configCount * repetitions
}

/** T82 : une trajectoire compte les periodes `start_period` a `periods_per_trajectory`. */
function periodCount(manifest: ConductManifest): number {
  const last = manifest.periods_per_trajectory ?? 0
  const start = typeof manifest.start_period === 'number' && Number.isInteger(manifest.start_period) ? manifest.start_period : 1
  return trajectoryCount(manifest) * Math.max(0, last - Math.max(1, start) + 1)
}

/** Forme EFFECTIVE du prérequis budget, échoée telle quelle (section II du
 *  contrat) — jamais devinée : `unbounded: true` SEULEMENT si le manifeste le
 *  déclare mot pour mot, sinon le plafond déclaré. */
function effectiveBudget(manifest: ConductManifest): Readonly<Json> {
  if (manifest.budget?.unbounded === true) return { unbounded: true }
  return { cap_micro_usd: String(manifest.budget?.cap_micro_usd ?? '0') }
}

/** Voir l'en-tête du fichier : substitut d'une absence de plafond, jamais
 *  littéralement infini (PostgreSQL n'a pas cette notion), mais hors de
 *  portée de tout manifeste que cette tâche exerce. */
const UNBOUNDED_BUDGET_LIMIT_MICRO_USD = '1000000000000000000000000000000' // 10^30 micro-USD

function budgetLimit(manifest: ConductManifest): string {
  if (manifest.budget?.unbounded === true) return UNBOUNDED_BUDGET_LIMIT_MICRO_USD
  return String(manifest.budget?.cap_micro_usd ?? '0')
}

/* ══════════════════════ plan : une trajectoire par (groupe,clone,config,rep) */

interface ConductTrajectoryPlan {
  readonly trajectory_key: string
  readonly parent_project_id: string
  readonly scenario_id: string
  readonly configuration_id: string
  /** T76 : identite du couple (groupe, clone, repetition), commune a toutes
   *  les configurations -- les bras d'une meme repetition sont apparies. */
  readonly pairing_key: string
}

/**
 * Même produit cartésien que `planPilotTrajectories` (T39, `./pilot.ts`),
 * mais chaque trajectoire reçoit ICI sa propre identité STABLE
 * (`trajectory_key`) : déterministe depuis l'identité de CAMPAGNE
 * (`campaignId`) et sa position dans le manifeste — jamais fournie par
 * l'appelant (`acceptance/T46.spec.ts`, section « LA RAISON… »), et STABLE
 * entre deux invocations successives sur le même manifeste et la même
 * campagne (A5 : la seconde invocation doit retrouver le MÊME ensemble).
 */
function planConductTrajectories(campaignId: string, manifest: ConductManifest): ConductTrajectoryPlan[] {
  const groups = manifest.corpus?.groups ?? []
  const configurations = manifest.configurations ?? []
  const repetitions = manifest.repetitions ?? 0
  const plans: ConductTrajectoryPlan[] = []
  groups.forEach((group, groupIndex) => {
    for (const cloneInstanceId of group.clone_instance_ids) {
      // Répétition À L'EXTÉRIEUR, bras à l'intérieur : T1, M1, H1, T2, M2, H2…
      // Les bras d'une même répétition s'exécutent côte à côte dans le temps,
      // de sorte qu'une dérive de l'environnement au fil des jours se répartit
      // sur les bras au lieu de se confondre avec l'un d'eux. Les clés
      // (trajectory_key, pairing_key) ne dépendent que de l'identité, jamais
      // de la position : la reprise retrouve chaque trajectoire là où elle
      // s'est arrêtée, quel que soit l'ordre.
      for (let rep = 1; rep <= repetitions; rep += 1) {
        for (const configurationId of configurations) {
          plans.push({
            trajectory_key: `${campaignId}--g${String(groupIndex)}--${cloneInstanceId}--${configurationId}--rep${String(rep)}`,
            // L'identité du PARENT reste celle du GROUPE (même règle que T39) —
            // jamais celle du clone.
            parent_project_id: group.source_parent_project_id,
            scenario_id: group.source_scenario_id,
            configuration_id: configurationId,
            pairing_key: `${campaignId}--g${String(groupIndex)}--${cloneInstanceId}--rep${String(rep)}`,
          })
        }
      }
    }
  })
  return plans
}

/* ══════════════════════════════════ PostgreSQL réel (psql, comme run-period) */

function socketDir(): string {
  const h = process.env.PGHOST
  if (h !== undefined && h.startsWith('/') && fs.existsSync(h)) return h
  return '/var/run/postgresql'
}
function pgUser(): string {
  return process.env.PGUSER ?? os.userInfo().username
}
function dsnFor(db: string): string {
  return `postgresql://${encodeURIComponent(pgUser())}@/${encodeURIComponent(db)}?host=${encodeURIComponent(socketDir())}`
}

function runPsql(db: string, sql: string): string {
  try {
    return execFileSync('psql', psqlArgsFor(['-tAqX', '-F', '|', '-v', 'ON_ERROR_STOP=1', '-d', dsnFor(db)], sql), {
      input: psqlInputFor(sql),
      encoding: 'utf8',
      maxBuffer: PSQL_MAX_BUFFER,
      timeout: 60_000,
      stdio: [psqlInputFor(sql) === undefined ? 'ignore' : 'pipe', 'pipe', 'pipe'],
    }).trim()
  } catch (e) {
    const err = e as { stdout?: string; stderr?: string; message?: string }
    throw new Error(
      `pilot-conduct.psql(${db}) a échoué : ${(err.stdout ?? '') + (err.stderr ?? '') + (err.message ?? '')}`.slice(
        0,
        800,
      ),
    )
  }
}

const sqlLit = (s: string): string => `'${s.replace(/'/g, "''")}'`

const TRAJECTORIES_TABLE = 'bench_pilot_conduct_trajectories'
const PERIODS_TABLE = 'bench_pilot_conduct_periods'

function ensureConductTables(db: string): void {
  runPsql(
    db,
    `CREATE TABLE IF NOT EXISTS ${TRAJECTORIES_TABLE} (
       campaign_id text NOT NULL,
       trajectory_key text NOT NULL,
       parent_project_id text NOT NULL,
       scenario_id text NOT NULL,
       configuration_id text NOT NULL,
       created_at timestamptz NOT NULL DEFAULT now(),
       PRIMARY KEY (campaign_id, trajectory_key)
     )`,
  )
  runPsql(
    db,
    `CREATE TABLE IF NOT EXISTS ${PERIODS_TABLE} (
       campaign_id text NOT NULL,
       trajectory_key text NOT NULL,
       period_index integer NOT NULL,
       model_call_ids jsonb NOT NULL,
       created_at timestamptz NOT NULL DEFAULT now(),
       PRIMARY KEY (campaign_id, trajectory_key, period_index)
     )`,
  )
}

/**
 * Compile, PUIS PERSISTE (idempotent — `ON CONFLICT … DO NOTHING`), chaque
 * trajectoire du manifeste sous cette campagne. La LECTURE qui alimente la
 * réponse (`readPersistedTrajectories` ci-dessous) se fait TOUJOURS depuis
 * cette table, jamais depuis `plans` directement — l'identité de campagne est
 * ainsi PERSISTÉE et RELUE, jamais recompilée à chaque appel (A5).
 */
function persistCompiledTrajectories(db: string, campaignId: string, plans: readonly ConductTrajectoryPlan[]): void {
  for (const p of plans) {
    runPsql(
      db,
      `INSERT INTO ${TRAJECTORIES_TABLE}(campaign_id, trajectory_key, parent_project_id, scenario_id, configuration_id)
         VALUES (${sqlLit(campaignId)}, ${sqlLit(p.trajectory_key)}, ${sqlLit(p.parent_project_id)}, ${sqlLit(p.scenario_id)}, ${sqlLit(p.configuration_id)})
       ON CONFLICT (campaign_id, trajectory_key) DO NOTHING`,
    )
  }
}

interface PersistedTrajectory {
  readonly trajectory_key: string
  readonly parent_project_id: string
  readonly scenario_id: string
  readonly configuration_id: string
}

function readPersistedTrajectories(db: string, campaignId: string): PersistedTrajectory[] {
  const out = runPsql(
    db,
    `SELECT trajectory_key, parent_project_id, scenario_id, configuration_id FROM ${TRAJECTORIES_TABLE}
       WHERE campaign_id = ${sqlLit(campaignId)} ORDER BY trajectory_key`,
  )
  if (out === '') return []
  return out.split('\n').map((line) => {
    const fields = line.split('|')
    return {
      trajectory_key: fields[0] ?? '',
      parent_project_id: fields[1] ?? '',
      scenario_id: fields[2] ?? '',
      configuration_id: fields[3] ?? '',
    }
  })
}

function countPersistedPeriods(db: string, campaignId: string, trajectoryKey: string): number {
  const out = runPsql(
    db,
    `SELECT COUNT(*) FROM ${PERIODS_TABLE} WHERE campaign_id = ${sqlLit(campaignId)} AND trajectory_key = ${sqlLit(trajectoryKey)}`,
  )
  const n = Number.parseInt(out, 10)
  return Number.isInteger(n) ? n : 0
}

function totalPersistedPeriods(db: string, campaignId: string): number {
  const out = runPsql(db, `SELECT COUNT(*) FROM ${PERIODS_TABLE} WHERE campaign_id = ${sqlLit(campaignId)}`)
  const n = Number.parseInt(out, 10)
  return Number.isInteger(n) ? n : 0
}

function persistPeriod(
  db: string,
  campaignId: string,
  trajectoryKey: string,
  periodIndex: number,
  modelCallIds: readonly string[],
): void {
  runPsql(
    db,
    `INSERT INTO ${PERIODS_TABLE}(campaign_id, trajectory_key, period_index, model_call_ids)
       VALUES (${sqlLit(campaignId)}, ${sqlLit(trajectoryKey)}, ${String(periodIndex)}, ${sqlLit(JSON.stringify(modelCallIds))}::jsonb)
     ON CONFLICT (campaign_id, trajectory_key, period_index) DO NOTHING`,
  )
}

interface PersistedPeriod {
  readonly trajectory_key: string
  readonly period_index: number
  readonly model_call_ids: readonly string[]
}

function parseModelCallIds(raw: string | undefined): string[] {
  if (raw === undefined || raw === '') return []
  try {
    const parsed = JSON.parse(raw) as unknown
    return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === 'string') : []
  } catch {
    return []
  }
}

function readPersistedPeriods(db: string, campaignId: string): PersistedPeriod[] {
  const out = runPsql(
    db,
    `SELECT trajectory_key, period_index, model_call_ids::text FROM ${PERIODS_TABLE}
       WHERE campaign_id = ${sqlLit(campaignId)} ORDER BY trajectory_key, period_index`,
  )
  if (out === '') return []
  return out.split('\n').map((line) => {
    const fields = line.split('|')
    const periodIndex = Number.parseInt(fields[1] ?? '', 10)
    return {
      trajectory_key: fields[0] ?? '',
      period_index: Number.isInteger(periodIndex) ? periodIndex : 0,
      model_call_ids: parseModelCallIds(fields[2]),
    }
  })
}

/* ══════════════════════ token_report : agrégat CUMULATIF (A3) ═══════════ */

/** Les cinq catégories ADR-002, reprises à l'identique de `@bench/gateway`
 *  (T44, ADR-007 L145) — jamais une sixième (ce fichier ne dispatche que des
 *  réponses FINES, section « Le modèle appelé » ci-dessus, donc aucun appel
 *  de cette tâche ne porte `cache_unresolved`). */
const TOKEN_CATEGORIES = ['input_fresh', 'cache_write_5m', 'cache_write_1h', 'cache_read', 'output'] as const

function numOrZero(v: unknown): number {
  return typeof v === 'number' && Number.isFinite(v) ? v : 0
}

function zeroVector(): Record<string, number> {
  return { input_fresh: 0, cache_write_5m: 0, cache_write_1h: 0, cache_read: 0, output: 0 }
}

/**
 * Reconstruit `token_report.by_model`, CUMULATIF sur toutes les périodes
 * persistées pour la campagne, par relecture DIRECTE de `getModelCall`
 * (`@bench/gateway`, déjà prouvé par T44) — jamais un compteur tenu en
 * mémoire par ce fichier, qui pourrait diverger de ce que la base porte
 * réellement (même discipline que la suite d'acceptation elle-même, IV.3).
 */
async function buildTokenReport(handle: unknown, periods: readonly PersistedPeriod[]): Promise<Readonly<Json>> {
  const byModel = new Map<string, Record<string, number>>()
  const ids = [...new Set(periods.flatMap((p) => p.model_call_ids))]
  for (const id of ids) {
    const record: ModelCallRecord | null = await getModelCall(handle, { model_call_id: id })
    const model = record?.model !== undefined && record.model.length > 0 ? record.model : 'UNKNOWN'
    const usage = (record?.usage ?? {}) as Record<string, unknown>
    const vector = byModel.get(model) ?? zeroVector()
    for (const cat of TOKEN_CATEGORIES) {
      vector[cat] = (vector[cat] ?? 0) + numOrZero(usage[cat])
    }
    byModel.set(model, vector)
  }
  return { by_model: Object.fromEntries(byModel) }
}

/* ══════════════════════════════════ conductPilot (T46) ═══════════════════ */

export interface ConductPilotInput {
  readonly manifestPath: string
  /** Identité SUPÉRIEURE (la CAMPAGNE, A5) — jamais l'identité de trajectoire
   *  que `run-period` connaît déjà (ADR-007 L121). */
  readonly campaignId: string
  readonly postgresDatabase: string
  readonly s3Bucket: string
  readonly provider: string
  readonly mode: string
  /** Point d'injection nommé (cahier:L141) : arrête le processus APRÈS avoir
   *  persisté exactement ce nombre de périodes au total pour la campagne
   *  (compte global, toutes trajectoires confondues). */
  readonly testStopAfterPeriods?: number | undefined
  /** `--live` (T49, ADR-008 L98) — SEULEMENT quand `provider === 'claude-cli'` ;
   *  ignoré sous `--provider fake` (A5 : le comportement de T46 est inchangé). */
  readonly live?: boolean | undefined
  /** `--candidate-workspace-root` (T49, même nom et même rôle que
   *  `./candidate-period.ts`, T48) — EXIGÉ quand `provider === 'claude-cli'`. */
  readonly candidateWorkspaceRoot?: string | undefined
}

/* ═══════════ T78 — racine d'espaces de travail hors du depot du banc ═════ */

/** Chemin REEL d'un chemin peut-etre inexistant : `realpath` du plus proche
 *  ancetre existant, suivi des composants qui n'existent pas encore. Un lien
 *  symbolique hors du depot qui pointe dans le depot se resout donc DANS le
 *  depot (ADR-022, point 1 : c'est l'emplacement physique qui compte). */
function realPathOfDeepestExistingAncestor(p: string): string {
  let head = path.resolve(p)
  const rest: string[] = []
  for (;;) {
    try {
      return path.join(fs.realpathSync(head), ...rest.reverse())
    } catch {
      const parent = path.dirname(head)
      if (parent === head) return path.join(head, ...rest.reverse())
      rest.push(path.basename(head))
      head = parent
    }
  }
}

/** Racine du depot du banc : le premier ancetre de CE module (sa source ou
 *  son `dist/`) qui porte `pnpm-workspace.yaml`. `null` hors d'un depot (le
 *  module serait alors installe ailleurs, et aucun depot n'est a proteger). */
function benchRepoRoot(): string | null {
  let dir: string
  try {
    dir = path.dirname(fileURLToPath(import.meta.url))
  } catch {
    return null
  }
  for (;;) {
    if (fs.existsSync(path.join(dir, 'pnpm-workspace.yaml'))) return dir
    const parent = path.dirname(dir)
    if (parent === dir) return null
    dir = parent
  }
}

/** `child` est-il `parent` ou sous lui ? (chemins deja reels) */
function isSameOrInside(child: string, parent: string): boolean {
  const rel = path.relative(parent, child)
  return rel === '' || (rel !== '..' && !rel.startsWith(`..${path.sep}`) && !path.isAbsolute(rel))
}

/**
 * T78.A3 (ADR-022 decision 1) -- refuse une racine `--candidate-workspace-root`
 * egale au depot du banc ou situee dans l'un de ses sous-repertoires, en
 * comparant les chemins REELS (liens resolus) : un espace de travail dans le
 * depot donnerait au candidat le `CLAUDE.md` du banc et ses racines de
 * reference. Le refus nomme le chemin donne ET son chemin reel. N'ecrit rien.
 */
function assertWorkspaceRootOutsideBenchRepo(root: string): void {
  const repo = benchRepoRoot()
  if (repo === null) return
  const repoReal = realPathOfDeepestExistingAncestor(repo)
  const rootReal = realPathOfDeepestExistingAncestor(root)
  if (isSameOrInside(rootReal, repoReal)) {
    throw new Error(
      `bench pilot-conduct refusé : --candidate-workspace-root ${root} (chemin réel ${rootReal}) ` +
        `est dans le dépôt du banc ${repoReal} — l'espace de travail du candidat doit se trouver hors du dépôt (ADR-022)`,
    )
  }
}

/* ═══════════ T79 — reprise F-PLATFORM sans periode non notee ═════════════ */

/** `git` dans l'espace d'un candidat, sans heriter d'un GIT_DIR / GIT_WORK_TREE
 *  ambiant (un crochet git de l'appelant ne doit jamais rediriger ces
 *  commandes vers un autre depot). */
function gitInWorkspace(workspaceDir: string, args: readonly string[]): void {
  const env = { ...process.env }
  for (const k of ['GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR']) delete env[k]
  execFileSync('git', [...args], { cwd: workspaceDir, env, stdio: ['ignore', 'ignore', 'pipe'] })
}

/**
 * T79.A2 (ADR-022 decision 2) -- remet l'espace de travail EXACTEMENT sur
 * `commitSha` : `git reset --hard` (fichiers suivis modifies retires, HEAD sur
 * ce commit) puis `git clean -fdx` (fichiers et repertoires non suivis, ignores
 * compris : rien de ce qu'a laisse une session tuee, ou une execution du
 * candidat, ne survit a la reprise). `docs/` est suivi : le moteur le reecrit
 * de toute facon pour la periode avant la session (T73).
 */
function resetWorkspaceToCommit(workspaceDir: string, commitSha: string): void {
  gitInWorkspace(workspaceDir, ['reset', '--quiet', '--hard', commitSha])
  gitInWorkspace(workspaceDir, ['clean', '-q', '-f', '-d', '-x'])
}

/** Session persistee exploitable a la reprise : son espace et son commit existent. */
function assertResumable(trajectoryKey: string, periodIndex: number, workspaceDir: string, commitSha: string): void {
  if (workspaceDir === '' || commitSha === '' || !fs.existsSync(workspaceDir)) {
    throw new Error(
      `bench pilot-conduct : reprise impossible pour ${trajectoryKey} période ${String(periodIndex)} : ` +
        `espace ${workspaceDir || '(absent)'} ou commit ${commitSha || '(absent)'} introuvable`,
    )
  }
}

/**
 * T79.A1 (ADR-022 decision 2) -- avant TOUTE nouvelle session de la campagne :
 * chaque session persistee (`bench_claude_cli_periods`) d'une trajectoire
 * F-PLATFORM sans ligne notee (`bench_f_platform_pilot_periods`) est notee, par
 * ordre de periode, sur SON commit persiste, avec l'usage et la sortie brute
 * persistes -- jamais une nouvelle session pour elle. La notation execute le
 * `candidate.mjs` de l'arbre de travail : l'espace est donc d'abord remis sur
 * ce commit.
 */
async function scorePersistedUnscoredFPlatformSessions(
  db: string,
  plans: readonly ConductTrajectoryPlan[],
  arms: readonly PilotArm[],
  startPeriod: number,
  background: ConductBackground | null,
  qaGate: QaGateContext | null,
): Promise<void> {
  for (const plan of plans) {
    if (plan.scenario_id !== F_PLATFORM_SCENARIO_ID) continue
    // T96 : une trajectoire arretee par le garde-fou n'est plus jouee ni notee.
    if (qaGate !== null && hasGuardrailStop(db, qaGate.campaignId, plan.trajectory_key)) continue
    for (const session of readPersistedClaudeCliSessions(db, plan.trajectory_key)) {
      if (hasFPlatformPilotPeriod(db, plan.trajectory_key, session.period_index)) continue
      assertResumable(plan.trajectory_key, session.period_index, session.workspace_dir, session.commit_sha)
      const arm = armOfConfiguration(arms, plan.configuration_id)
      // T86 (ADR-025 decision 6) : avec la porte de QA, la periode reprend au
      // premier tour non persiste (tours persistes gardes, espace remis sur le
      // commit du dernier), puis est notee au vert.
      if (qaGate !== null) {
        const stopped = await gateAndScoreFPlatformPeriod(db, plan, arm, session.period_index, session, undefined, true, qaGate, startPeriod, background)
        if (stopped) break
        continue
      }
      resetWorkspaceToCommit(session.workspace_dir, session.commit_sha)
      // Hors porte de QA : jamais F-PLATFORM-NET (`net` exige `qa_gate`).
      await controlFPlatformPilotPeriod({
        postgresDatabase: db,
        trajectoryKey: plan.trajectory_key,
        configurationId: plan.configuration_id,
        arm: arm?.arm ?? null,
        periodIndex: session.period_index,
        workspaceDir: session.workspace_dir,
        commitSha: session.commit_sha,
        usage: session.usage,
        rawOutput: session.raw_output,
        pairingKey: plan.pairing_key,
        base: baseOfArm(arm, startPeriod),
        ...(background !== null ? { backgroundFlowsRoot: background.flowsRoot } : {}),
      })
    }
  }
}

/** T82 : la base d'un bras pour la notation (regressions contre la base). */
function baseOfArm(arm: PilotArm | null, startPeriod: number): { archive: string; startPeriod: number } | undefined {
  if (arm?.base === undefined || startPeriod <= 1) return undefined
  return { archive: arm.base.archive, startPeriod }
}

/**
 * T79.A2 -- avant la PREMIERE nouvelle session d'une trajectoire F-PLATFORM
 * dans cette execution : l'espace est remis sur le commit de sa derniere
 * session persistee (fichiers modifies ou non suivis d'une session interrompue
 * retires). Sans session persistee, rien a remettre.
 */
function resetFPlatformWorkspaceToLastSession(db: string, trajectoryKey: string, qaGate: boolean): void {
  const sessions = readPersistedClaudeCliSessions(db, trajectoryKey)
  const last = sessions[sessions.length - 1]
  if (last === undefined) return
  assertResumable(trajectoryKey, last.period_index, last.workspace_dir, last.commit_sha)
  // T86 : avec la porte de QA, le commit de la periode est celui de son
  // dernier tour persiste (celui qui a rendu la porte verte).
  const commit = qaGate ? (lastQaGateTurnCommit(db, trajectoryKey, last.period_index) ?? last.commit_sha) : last.commit_sha
  resetWorkspaceToCommit(last.workspace_dir, commit)
}

/**
 * T86 (ADR-025 decisions 1 a 4) -- la porte de QA d'une periode F-PLATFORM
 * puis sa notation : la boucle de `runFPlatformQaGate` jusqu'au vert, puis la
 * notation de T76 sur le commit du dernier tour, avec l'usage et les sorties de
 * TOUS les tours (cout de la periode = somme de leurs jetons).
 *
 * T96 : un bras a garde-fou passe a la porte le plafond de CETTE periode ;
 * un arret persiste la marque, la periode n'est pas notee, et `true` est rendu
 * (la trajectoire ne joue plus aucune periode).
 */
async function gateAndScoreFPlatformPeriod(
  db: string,
  plan: ConductTrajectoryPlan,
  arm: PilotArm | null,
  periodIndex: number,
  delivery: QaGateDelivery,
  deliveryWallMs: number | undefined,
  resume: boolean,
  ctx: QaGateContext,
  startPeriod: number,
  background: ConductBackground | null,
): Promise<boolean> {
  // T94 : trajectoire F-PLATFORM-NET -- porte et note en boite noire.
  const netService = netServiceOf(ctx, plan.trajectory_key)
  const net = netService === undefined ? {} : { net: { service: netService } }
  // Extension (bras O) : les corrections sous le modele et l'effort du bras.
  const session = armSessionModel(arm, ctx.model, ctx.effort)
  // T96 : le garde-fou du bras, plafond de cout de cette periode.
  const caps = arm === null ? undefined : ctx.guardrails.get(arm.arm)
  const capUsd = caps?.periods.get(periodIndex)
  if (caps !== undefined && capUsd === undefined) {
    throw new Error(`bench pilot-conduct : garde-fou du bras ${JSON.stringify(caps.arm)} sans plafond pour la période ${String(periodIndex)} (${caps.caps_file})`)
  }
  const { turns, stop } = await runFPlatformQaGate({
    ...net,
    postgresDatabase: db,
    trajectoryKey: plan.trajectory_key,
    periodIndex,
    pairingKey: plan.pairing_key,
    candidateWorkspaceRoot: ctx.candidateWorkspaceRoot,
    model: session.model,
    effort: session.effort,
    methodInstruction: arm?.method_instruction ?? null,
    // T91 : le hook de tests du bras, pour ses corrections.
    testHook: arm?.test_hook === true,
    ...(background !== null ? { backgroundFlowsRoot: background.flowsRoot } : {}),
    delivery,
    deliveryWallMs,
    resume,
    ...(caps !== undefined && capUsd !== undefined ? { guardrail: { capUsd, maxCorrections: caps.max_corrections } } : {}),
  })
  if (stop !== null) {
    persistGuardrailStop(db, ctx.campaignId, plan, (arm as PilotArm).arm, periodIndex, stop)
    return true
  }
  const green = turns[turns.length - 1]
  if (green === undefined) throw new Error(`bench pilot-conduct : porte de QA sans tour pour ${plan.trajectory_key} période ${String(periodIndex)}`)
  const walls = turns.map((t) => t.wall_ms).filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
  await controlFPlatformPilotPeriod({
    postgresDatabase: db,
    trajectoryKey: plan.trajectory_key,
    configurationId: plan.configuration_id,
    arm: arm?.arm ?? null,
    periodIndex,
    workspaceDir: green.workspace_dir,
    commitSha: green.commit_sha,
    usage: turns.flatMap((t) => t.usage),
    rawOutput: green.raw_output,
    rawOutputs: turns.map((t) => t.raw_output),
    ...net,
    sessionWallMs: walls.length === 0 ? undefined : walls.reduce((a, b) => a + b, 0),
    pairingKey: plan.pairing_key,
    base: baseOfArm(arm, startPeriod),
    ...(background !== null ? { backgroundFlowsRoot: background.flowsRoot } : {}),
  })
  return false
}

/**
 * Branche `--provider claude-cli` de `conductPilot` (T49, ADR-008
 * L149/L151). Conduit chaque trajectoire compilee du manifeste, PERIODE PAR
 * PERIODE, via `runPeriodOnceClaudeCli` (`./run-period-claude-cli.ts`,
 * T47/T48) — jamais le fournisseur factice ni le budget reel de
 * `@bench/billing` (voir l'en-tete du fichier, « Le modele appele »
 * pour T46 : ce chemin ne s'applique qu'au fournisseur factice). Refuse
 * AVANT TOUT APPEL si `--live` est absent (A6, meme discipline que
 * `run-period --provider claude-cli`) ou si `--candidate-workspace-root`
 * manque.
 */
async function conductPilotClaudeCli(
  input: ConductPilotInput,
  manifest: ConductManifest,
  plans: readonly ConductTrajectoryPlan[],
  effort: EffortLevel | undefined,
  arms: readonly PilotArm[],
  startPeriod: number,
  background: ConductBackground | null,
  xlCells: XlCells | null,
  qaGateOn: boolean,
  netOn = false,
  guardrails: ReadonlyMap<string, PilotArmGuardrailCaps> = new Map(),
): Promise<Readonly<Json>> {
  if (input.live !== true) {
    throw new Error(
      "bench pilot-conduct --provider claude-cli refusé : --live absent (ADR-008:L98) — le fournisseur claude-cli n'est jamais invoqué",
    )
  }
  if (input.candidateWorkspaceRoot === undefined) {
    throw new Error('bench pilot-conduct --provider claude-cli exige --candidate-workspace-root')
  }
  const modelName = manifest.model?.name
  if (modelName === undefined || modelName.length === 0) {
    throw new Error('bench pilot-conduct --provider claude-cli exige model.name dans le manifeste')
  }

  const db = input.postgresDatabase
  const campaignId = input.campaignId
  const periodsPerTrajectory = manifest.periods_per_trajectory ?? 0
  // T66 (ADR-018 decision 1) : F-LONG compte douze periodes, jamais plus.
  if (plans.some((p) => p.scenario_id === F_LONG_SCENARIO_ID) && periodsPerTrajectory > F_LONG_PERIOD_COUNT) {
    throw new Error(
      `bench pilot-conduct refusé : periods_per_trajectory=${String(periodsPerTrajectory)} au-delà des ${String(F_LONG_PERIOD_COUNT)} périodes de F-LONG (ADR-018)`,
    )
  }
  // T73 (ADR-021 decision 2) : F-PLATFORM compte vingt-quatre periodes, jamais plus.
  if (plans.some((p) => p.scenario_id === F_PLATFORM_SCENARIO_ID) && periodsPerTrajectory > F_PLATFORM_PERIOD_COUNT) {
    throw new Error(
      `bench pilot-conduct refusé : periods_per_trajectory=${String(periodsPerTrajectory)} au-delà des ${String(F_PLATFORM_PERIOD_COUNT)} périodes de F-PLATFORM (ADR-021)`,
    )
  }
  const candidateWorkspaceRoot = input.candidateWorkspaceRoot
  // T86 (ADR-025) : la porte de QA de chaque periode F-PLATFORM.
  // T94 (II.2.a) : au demarrage de chaque trajectoire F-PLATFORM-NET, avant sa
  // premiere session (idempotent a la reprise), sa base et ses topics.
  let netServices: Map<string, TrajectoryService> | null = null
  if (netOn) {
    // T93 (II.6) : cette execution de la campagne commence (elle ne sera
    // terminee que si elle va a son terme) ; puis, AVANT le provisionnement de
    // ses trajectoires, le balayage des trajectoires orphelines, celles de SA
    // campagne exclues (la reprise T79 retrouve les siennes).
    runPsql(db, campaignRunStartedSql(campaignId))
    const sweep = await sweepOrphanTrajectoryServices({
      excludeCampaign: { database: db, campaignId },
      excludeNames: plans.map((p) => trajectoryServiceName(p.trajectory_key)),
    })
    if (sweep.removed.length > 0 || sweep.errors.length > 0) {
      process.stderr.write(
        `bench pilot-conduct : trajectoires orphelines supprimees : ${sweep.removed.map((r) => r.name).join(', ') || 'aucune'}${sweep.errors.length > 0 ? ` ; echecs : ${sweep.errors.join(' ; ')}` : ''}\n`,
      )
    }
    netServices = new Map()
    for (const p of plans) {
      if (p.scenario_id !== F_PLATFORM_SCENARIO_ID) continue
      netServices.set(p.trajectory_key, await provisionTrajectoryService({ trajectoryId: p.trajectory_key, campaign: { database: db, campaignId } }))
    }
  }
  const qaGate: QaGateContext | null = qaGateOn ? { model: modelName, effort, candidateWorkspaceRoot, netServices, campaignId, guardrails } : null
  let interrupted = false
  let totalSoFar = plans.reduce((sum, p) => sum + countClaudeCliPeriods(db, p.trajectory_key), 0)

  // T79.A1 (ADR-022 decision 2) : une session persistee sans notation est
  // notee sur son commit AVANT toute nouvelle session de la campagne.
  await scorePersistedUnscoredFPlatformSessions(db, plans, arms, startPeriod, background, qaGate)

  outer: for (const plan of plans) {
    // T96 : une trajectoire arretee par le garde-fou ne joue plus aucune periode.
    if (qaGate !== null && hasGuardrailStop(db, campaignId, plan.trajectory_key)) continue
    const already = countClaudeCliPeriods(db, plan.trajectory_key)
    // T82 (ADR-024 decision 1) : une trajectoire a les periodes start_period
    // a periods_per_trajectory ; aucune session avant start_period.
    const first = startPeriod + already
    for (let i = first; i <= periodsPerTrajectory; i += 1) {
      if (input.testStopAfterPeriods !== undefined && totalSoFar >= input.testStopAfterPeriods) {
        interrupted = true
        break outer
      }
      // T79.A2 : a la reprise d'une trajectoire F-PLATFORM deja commencee, sa
      // premiere session de cette execution part du commit de sa derniere
      // session persistee, sur un espace sans fichier modifie ni non suivi.
      if (i === first && already > 0 && plan.scenario_id === F_PLATFORM_SCENARIO_ID) {
        resetFPlatformWorkspaceToLastSession(db, plan.trajectory_key, qaGate !== null)
      }
      // T76 (ADR-021 decision 5) : la consigne de methode du bras de CETTE
      // configuration, lue dans le manifeste, ajoutee au prompt commun.
      const arm = armOfConfiguration(arms, plan.configuration_id)
      // Extension (bras O) : le modele et l'effort du bras, sinon ceux du manifeste.
      const session = armSessionModel(arm, modelName, effort)
      const sessionStartedAt = Date.now()
      const outcome = await runPeriodOnceClaudeCli({
        campaignId: plan.trajectory_key,
        postgresDatabase: db,
        live: true,
        model: session.model,
        candidateWorkspaceRoot: input.candidateWorkspaceRoot,
        scenarioId: plan.scenario_id,
        effort: session.effort,
        methodInstruction: arm?.method_instruction ?? null,
        // T91 (ADR-027 decision 4) : le hook de tests du bras `test_hook`.
        testHook: arm?.test_hook === true,
        // T94 : F-PLATFORM-NET -- documents NET, `.env`, hook et prompt NET.
        ...(plan.scenario_id === F_PLATFORM_SCENARIO_ID && netServices !== null ? { platformNet: { service: netServiceOf(qaGate, plan.trajectory_key) as TrajectoryService } } : {}),
        // T82 : premiere periode, et base du bras restauree dans l espace
        // d une trajectoire sans session persistee (jamais a la reprise).
        startPeriod,
        ...(arm?.base !== undefined && already === 0 && i === first ? { baseArchive: arm.base.archive } : {}),
        // T83 : docs/modules/ et le renvoi de docs/spec.md, a chaque periode.
        ...(background !== null ? { backgroundBundle: background.bundle } : {}),
      })
      const sessionWallMs = Date.now() - sessionStartedAt
      if (!outcome.persisted) {
        throw new Error(
          `bench pilot-conduct : session claude-cli en échec pour ${plan.trajectory_key} période ${String(i)} : ${outcome.failure_reason ?? 'motif inconnu'}`,
        )
      }
      totalSoFar += 1

      // ── T52 (ADR-010 L46-48, L62) : « une période à candidat réel [...]
      // enchaîne la session, le commit, PUIS le lancement et le contrôle du
      // code de ce commit, DANS LE MÊME espace de travail ». Jamais une
      // commande séparée que l'appelant devrait enchaîner lui-même (voir
      // ADR-010, « Ce que la relecture a trouvé », point 1) : ce contrôle
      // porte EXACTEMENT le commit de fin que la session vient de produire
      // (`outcome.candidate`), dans SON PROPRE espace de travail --
      // `controlCandidateCommitOnce` (`./candidate-control-period.ts`) ne
      // restaure RIEN depuis S3, jamais un espace de travail sans rapport
      // (A3). Persisté sous `trajectory_key`, la MÊME identité qu'un appel
      // DIRECT et ULTÉRIEUR de `candidate-control-report` (T51, A5).
      if (outcome.candidate !== undefined && plan.scenario_id === F_LONG_SCENARIO_ID) {
        // ── T66 (ADR-018 decisions 2-5, ADR-019) : le commit de la session
        // joue la trajectoire principale de CETTE periode sur l'etat
        // persistant de la trajectoire, puis chaque regle active est notee
        // par execution reelle sur des copies de cet etat (T63/T68) ; les
        // mesures longitudinales (T65) sont recalculees et persistees.
        await controlFLongPilotPeriod({
          postgresDatabase: db,
          trajectoryKey: plan.trajectory_key,
          periodIndex: outcome.period_index ?? i,
          workspaceDir: outcome.candidate.workspace_dir,
          commitSha: outcome.candidate.commit_sha,
          usage: outcome.candidate.usage,
          stateRoot: candidateWorkspaceRoot,
        })
      } else if (outcome.candidate !== undefined && plan.scenario_id === F_PLATFORM_SCENARIO_ID && qaGate !== null) {
        // ── T86 (ADR-025) : la livraison est le tour 0 ; la periode suivante
        // ne demarre qu'au vert de la porte de QA, puis la periode est notee.
        // T96 : un arret du garde-fou passe a la trajectoire suivante.
        const stopped = await gateAndScoreFPlatformPeriod(
          db,
          plan,
          arm,
          outcome.period_index ?? i,
          outcome.candidate,
          sessionWallMs,
          false,
          qaGate,
          startPeriod,
          background,
        )
        if (stopped) continue outer
      } else if (outcome.candidate !== undefined && plan.scenario_id === F_PLATFORM_SCENARIO_ID) {
        // ── T76 (ADR-021 decisions 3 et 5) : le commit de la session est note
        // par les notateurs cible et differentiel de T74 (execution reelle),
        // ses regressions, couts et mesures de qualite du code sont persistes.
        await controlFPlatformPilotPeriod({
          postgresDatabase: db,
          trajectoryKey: plan.trajectory_key,
          configurationId: plan.configuration_id,
          arm: arm?.arm ?? null,
          periodIndex: outcome.period_index ?? i,
          workspaceDir: outcome.candidate.workspace_dir,
          commitSha: outcome.candidate.commit_sha,
          usage: outcome.candidate.usage,
          rawOutput: outcome.candidate.raw_output,
          sessionWallMs,
          pairingKey: plan.pairing_key,
          base: baseOfArm(arm, startPeriod),
          ...(background !== null ? { backgroundFlowsRoot: background.flowsRoot } : {}),
        })
      } else if (outcome.candidate !== undefined) {
        // F-PLATFORM (T73) : le contrôle du commit par le protocole du
        // scenario de demonstration ne s'applique pas ; ses contrôles ciblés
        // et différentiels sont l'objet de T74.
        await controlCandidateCommitOnce({
          campaignId: plan.trajectory_key,
          postgresDatabase: db,
          periodIndex: i,
          workspaceDir: outcome.candidate.workspace_dir,
          commitSha: outcome.candidate.commit_sha,
        })
      }
    }
  }

  // T93 (II.6.c) : l'execution est allee a son terme -- la campagne est
  // terminee ; une execution interrompue (ou tuee) la laisse non terminee.
  if (netOn && !interrupted) runPsql(db, campaignRunCompletedSql(campaignId))

  const persistedTrajectories = readPersistedTrajectories(db, campaignId)
  const periodsByTrajectory = new Map<string, number>()
  for (const t of persistedTrajectories) {
    periodsByTrajectory.set(t.trajectory_key, countClaudeCliPeriods(db, t.trajectory_key))
  }
  const totalPersisted = [...periodsByTrajectory.values()].reduce((sum, n) => sum + n, 0)
  const candidateByModel = aggregateClaudeCliUsage(
    db,
    persistedTrajectories.map((t) => t.trajectory_key),
  )

  // ── T52 (A5) : rapport de fin, statuts de CONTRÔLE -- relu DIRECTEMENT par
  // trajectoire via `candidateControlReport` (T51, DÉJÀ PROUVÉ, JAMAIS
  // réinventé ici), pour que ce champ et une lecture INDÉPENDANTE ultérieure
  // (`bench candidate-control-report --campaign-id <trajectory_key>`)
  // portent EXACTEMENT les mêmes valeurs persistées.
  const candidateControlReports = await Promise.all(
    persistedTrajectories.map(async (t) => {
      const report = await candidateControlReport({ campaignId: t.trajectory_key, postgresDatabase: db })
      return { trajectory_key: t.trajectory_key, periods: report.periods }
    }),
  )

  return {
    schema: 'bench.pilot_conduct.result/1',
    campaign_id: campaignId,
    trajectory_count: trajectoryCount(manifest),
    period_count: periodCount(manifest),
    periods_persisted: totalPersisted,
    ready: true,
    missing_prerequisites: [],
    interrupted,
    budget: effectiveBudget(manifest),
    // T60 (ADR-017:L33) -- l'effort utilise pour la campagne, ou `null`
    // litteralement quand le manifeste n'en porte pas (jamais omis).
    effort: effort ?? null,
    trajectories: persistedTrajectories.map((t) => ({
      trajectory_key: t.trajectory_key,
      parent_project_id: t.parent_project_id,
      scenario_id: t.scenario_id,
      configuration_id: t.configuration_id,
      periods_persisted: periodsByTrajectory.get(t.trajectory_key) ?? 0,
    })),
    periods: [],
    token_report: { by_model: {} },
    candidate_token_report: { by_model: candidateByModel },
    candidate_control_report: candidateControlReports,
    // T66 (ADR-018 L216, decision 6) : enregistrements de periode et agregat
    // par configuration du scenario F-LONG -- present seulement quand le
    // manifeste en porte une trajectoire.
    ...(persistedTrajectories.some((t) => t.scenario_id === F_LONG_SCENARIO_ID)
      ? {
          f_long: await fLongPilotReport({
            postgresDatabase: db,
            stateRoot: candidateWorkspaceRoot,
            trajectories: persistedTrajectories,
          }),
        }
      : {}),
    // T76 (ADR-021 decision 5, L218) : enregistrements de periode, statistiques
    // par bras et par periode, rapport de cout entre bras -- present seulement
    // quand le manifeste porte une trajectoire F-PLATFORM.
    ...(persistedTrajectories.some((t) => t.scenario_id === F_PLATFORM_SCENARIO_ID)
      ? {
          f_platform: await fPlatformPilotReport({
            postgresDatabase: db,
            trajectories: persistedTrajectories,
            arms,
            periodsPerTrajectory: manifest.periods_per_trajectory ?? 0,
            startPeriod,
            resampling: {
              ...(manifest.resampling?.max_draws !== undefined ? { maxDraws: manifest.resampling.max_draws } : {}),
              seed: manifest.resampling?.seed ?? campaignId,
            },
          }),
        }
      : {}),
    // T85 (ADR-024) : rapport de l'experience F-PLATFORM-XL -- present
    // seulement quand le manifeste declare `xl_cells`.
    ...(xlCells !== null
      ? {
          xl_analysis: fPlatformXlReport({
            postgresDatabase: db,
            cells: xlCells,
            arms,
            trajectories: persistedTrajectories.filter((t) => t.scenario_id === F_PLATFORM_SCENARIO_ID),
            startPeriod,
            lastPeriod: manifest.periods_per_trajectory ?? 0,
          }),
        }
      : {}),
    // T87 (ADR-025 decisions 4, 5 et 7) : rapport de l'experience
    // F-PLATFORM-QA -- present seulement quand le manifeste declare
    // `qa_gate: true`.
    ...(qaGateOn
      ? {
          qa_analysis: fPlatformQaReport({
            postgresDatabase: db,
            arms,
            trajectories: persistedTrajectories.filter((t) => t.scenario_id === F_PLATFORM_SCENARIO_ID),
            startPeriod,
            lastPeriod: manifest.periods_per_trajectory ?? 0,
          }),
        }
      : {}),
    // T88 (ADR-026) : rapport de l'experience F-PLATFORM-XL sous porte de QA
    // -- present seulement quand le manifeste declare `xl_cells` ET
    // `qa_gate: true`.
    ...(xlCells !== null && qaGateOn
      ? {
          xl_qa_analysis: fPlatformXlQaReport({
            postgresDatabase: db,
            cells: xlCells,
            arms,
            trajectories: persistedTrajectories.filter((t) => t.scenario_id === F_PLATFORM_SCENARIO_ID),
            startPeriod,
            lastPeriod: manifest.periods_per_trajectory ?? 0,
          }),
        }
      : {}),
  }
}

/**
 * `bench pilot-conduct` (T46, ADR-007 L157-L163). Refuse AVANT TOUTE
 * CONNEXION si un prérequis manque (même discipline que `runPilot`/T39,
 * `./pilot.ts`) — ni trajectoire ni période persistée pour ce `campaignId`
 * dans ce cas (A4(c)). Sinon, compile et PERSISTE chaque trajectoire, puis
 * l'avance, PÉRIODE PAR PÉRIODE, via `runPeriodOnce` (T23/T45) ET un appel
 * modèle réglé (`@bench/gateway`, T44/T17, sous un budget réel `@bench/
 * billing`, T16) — jusqu'à `periods_per_trajectory`, ou jusqu'à ce que
 * `testStopAfterPeriods` soit atteint pour la campagne entière.
 */
export async function conductPilot(input: ConductPilotInput): Promise<Readonly<Json>> {
  const manifest = loadConductManifest(input.manifestPath)
  // T60 (ADR-017:L31-32) -- VALIDE EN PREMIER, avant toute connexion
  // PostgreSQL (`ensureConductTables`/`applyMigrations`/`openStore` plus
  // bas) et avant toute invocation de la CLI `claude` : une valeur hors de
  // la liste jette ICI, donc ni écriture ni appel n'a jamais lieu.
  const effort = validatedManifestEffort(manifest)
  const missing = missingConductPrerequisites(manifest)
  if (missing.length > 0) {
    throw new Error(
      `bench pilot-conduct refusé : prérequis manquants ${JSON.stringify(missing)} ` +
        `(ADR-007:L161 — « un budget absent reste refusé comme l'exige T39 » ; cahier:L501 — ` +
        `un défaut de prérequis produit BLOCKED, jamais PASS)`,
    )
  }
  if (input.mode !== 'recorded' && input.mode !== 'live') {
    throw new Error(`bench pilot-conduct exige --mode recorded|live (reçu ${JSON.stringify(input.mode)})`)
  }
  if (input.provider !== 'fake' && input.provider !== 'claude-cli') {
    throw new Error(`bench pilot-conduct exige --provider fake|claude-cli (reçu ${JSON.stringify(input.provider)})`)
  }

  // T78 (ADR-022 decision 1) : une racine d'espaces de travail situee dans
  // le depot du banc (ou l'un de ses sous-repertoires, liens resolus) est
  // refusee AVANT toute ecriture, tout espace de travail et toute session.
  if (input.provider === 'claude-cli' && input.live === true && input.candidateWorkspaceRoot !== undefined) {
    assertWorkspaceRootOutsideBenchRepo(input.candidateWorkspaceRoot)
  }

  // T76 : les bras declares sont valides AVANT toute ecriture et tout appel.
  const arms = parsePilotArms(manifest.arms, manifest.configurations ?? [], manifestDirOf(input.manifestPath))

  // T82 (ADR-024 decision 1) : `start_period` et la base de chaque bras sont
  // valides, et l empreinte de chaque archive VERIFIEE, AVANT toute ecriture,
  // tout espace de travail et toute session. Un refus nomme le bras et les
  // deux empreintes.
  const startPeriod = parseStartPeriod(manifest.start_period, manifest.periods_per_trajectory ?? 0, arms)
  if (startPeriod > 1 && input.provider !== 'claude-cli') {
    throw new Error(`bench pilot-conduct refusé : start_period=${String(startPeriod)} exige --provider claude-cli`)
  }
  verifyPilotArmBases(arms)

  // T83 (ADR-024 decision 2) : le paquet de fond et la racine gelee sont
  // verifies AVANT toute ecriture et toute session.
  const background = parseConductBackground(manifest.background)
  if (background !== null && input.provider !== 'claude-cli') {
    throw new Error('bench pilot-conduct refusé : background exige --provider claude-cli')
  }

  // T85 : les cellules de l'experience F-PLATFORM-XL sont validees AVANT toute
  // ecriture et toute session (chaque cellule nomme un bras declare portant sa base).
  const xlCells = parseXlCells(manifest.xl_cells, arms)
  if (xlCells !== null && input.provider !== 'claude-cli') {
    throw new Error('bench pilot-conduct refusé : xl_cells exige --provider claude-cli')
  }

  // T86 (ADR-025) : `qa_gate` valide AVANT toute ecriture et toute session.
  const qaGate = parseQaGate(manifest.qa_gate)
  if (qaGate && input.provider !== 'claude-cli') {
    throw new Error('bench pilot-conduct refusé : qa_gate exige --provider claude-cli')
  }

  // T96 (ADR-028) : le garde-fou de chaque bras exige la porte de QA ; son
  // fichier de plafonds est lu, son empreinte verifiee et sa couverture des
  // periodes jouees controlee AVANT toute ecriture et toute session.
  const avecGardeFou = arms.filter((a) => a.guardrail !== undefined).map((a) => a.arm)
  if (avecGardeFou.length > 0 && !qaGate) {
    throw new Error(`bench pilot-conduct refusé : guardrail (bras ${JSON.stringify(avecGardeFou)}) exige qa_gate: true (ADR-028)`)
  }
  const guardrails = loadPilotArmGuardrails(arms, startPeriod, manifest.periods_per_trajectory ?? 0)

  // T94 (II.1) : `net` valide AVANT toute ecriture et toute session : porte de
  // QA, fournisseur claude-cli, espace VIERGE a P1 (ni base de bras, ni
  // start_period au-dela de 1), et pas de fond (ses flux parlent a candidate.mjs).
  const net = parseNet(manifest.net)
  if (net) {
    if (!qaGate) throw new Error('bench pilot-conduct refusé : net exige qa_gate: true (ADR-027)')
    if (input.provider !== 'claude-cli') throw new Error('bench pilot-conduct refusé : net exige --provider claude-cli')
    if (startPeriod !== 1) throw new Error(`bench pilot-conduct refusé : net exige un espace vierge a P1 (start_period=${String(startPeriod)})`)
    const avecBase = arms.filter((a) => a.base !== undefined).map((a) => a.arm)
    if (avecBase.length > 0) throw new Error(`bench pilot-conduct refusé : net exige un espace vierge a P1 (base declaree pour ${JSON.stringify(avecBase)})`)
    if (background !== null) throw new Error('bench pilot-conduct refusé : net est incompatible avec background (flux de fond du protocole candidate.mjs)')
  }

  // T77 (ADR-021 decision 6) : une campagne F-PLATFORM `--live` ne demarre
  // pas sans calibration REUSSIE de l'empreinte de la source de clauses en
  // vigueur dans le registre (BENCH_CALIBRATION_DIR, sinon le registre
  // versionne) -- refus CALIBRATION_REQUIRED AVANT toute ecriture
  // PostgreSQL, tout espace de travail et toute session.
  if (
    input.provider === 'claude-cli' &&
    input.live === true &&
    (manifest.corpus?.groups ?? []).some((g) => g.source_scenario_id === F_PLATFORM_SCENARIO_ID)
  ) {
    assertPlatformSourceCalibrated()
  }

  const db = input.postgresDatabase
  const campaignId = input.campaignId
  const plans = planConductTrajectories(campaignId, manifest)

  ensureConductTables(db)
  persistCompiledTrajectories(db, campaignId, plans)

  // ── T49 (ADR-008 L149) : branche ENTIEREMENT SEPAREE du fournisseur
  // `claude-cli`, qui ne traverse JAMAIS le fournisseur factice ni le budget
  // reel ci-dessous (voir l'en-tete de ./run-period-claude-cli.ts) — c'est ce
  // qui rend A5 (fournisseur factice inchange) vrai PAR CONSTRUCTION.
  if (input.provider === 'claude-cli') {
    return conductPilotClaudeCli(input, manifest, plans, effort, arms, startPeriod, background, xlCells, qaGate, net, guardrails)
  }

  const dsn = dsnFor(db)
  await applyMigrations({ dsn })
  const handle = openStore({ dsn })

  try {
    const budgetId = `pilot-conduct-budget-${campaignId}`
    await openBudget(handle, { budget_id: budgetId, limit: budgetLimit(manifest) })

    const tariffRaw = String(manifest.price?.tariff_micro_usd ?? '0')
    const tariff = { input_uncached_per_token: Number(tariffRaw), input_cached_per_token: 0, output_per_token: 0 }
    const modelName = manifest.model?.name
    const provider = createFakeProvider({
      provider: input.provider,
      ...(modelName !== undefined ? { model: modelName } : {}),
      // Réponse FINE (T44, ADR-002) : les cinq catégories, toujours des
      // entiers non négatifs — le contrat (V) ne prescrit aucune valeur
      // précise. UN SEUL jeton `input_fresh`, pour que le coût réglé
      // (tariff.input_uncached_per_token × ce jeton) égale exactement le
      // montant RÉSERVÉ ci-dessous (`tariffRaw`) — même convention que T39
      // (`./pilot.ts`, réponse à un seul jeton non mis en cache) : réserver
      // et régler un montant DIFFÉRENT romprait l'invariant de budget sans
      // rien apprendre sur le rapport de tokens, qui n'est pas affecté par
      // la VALEUR choisie ici (seules les clés comptent pour A3).
      responses: [
        {
          text: '',
          usage: {
            input_fresh_tokens: 1,
            cache_write_5m_tokens: 0,
            cache_write_1h_tokens: 0,
            cache_read_tokens: 0,
            output_tokens: 0,
          },
        },
      ],
    })

    const periodsPerTrajectory = manifest.periods_per_trajectory ?? 0
    let totalSoFar = totalPersistedPeriods(db, campaignId)
    let interrupted = false

    outer: for (const plan of plans) {
      const already = countPersistedPeriods(db, campaignId, plan.trajectory_key)
      for (let i = already + 1; i <= periodsPerTrajectory; i += 1) {
        if (input.testStopAfterPeriods !== undefined && totalSoFar >= input.testStopAfterPeriods) {
          interrupted = true
          break outer
        }

        // ── `run-period` (T23/T45) : l'identité PARAMÉTRÉE de CETTE trajectoire,
        // jamais une boucle aveugle (ADR-007, « Arbitrage »).
        const outcome = await runPeriodOnce({
          mode: 'recorded',
          campaignId: plan.trajectory_key,
          postgresDatabase: db,
          s3Bucket: input.s3Bucket,
          scenarioId: plan.scenario_id,
          configurationId: plan.configuration_id,
        })
        if (!outcome.ok) {
          throw new Error(
            `bench pilot-conduct : run-period a refusé la trajectoire ${plan.trajectory_key} (période ${String(i)}) : ${outcome.reason}`,
          )
        }

        // ── l'appel modèle RÉGLÉ de cette période (T44/T17/T16) — voir l'en-tête.
        const modelCallId = `mc-pilot-conduct-${campaignId}-${plan.trajectory_key}-p${String(i)}`
        const reservation = await reserveBudget(handle, { budget_id: budgetId, amount: tariffRaw })
        if (!reservation.accepted || reservation.reservation_id === undefined) {
          throw new Error(
            `bench pilot-conduct : réservation budgétaire refusée pour ${plan.trajectory_key}#${String(i)} ` +
              `(${reservation.code ?? 'INCONNU'}) — un plafond déclaré par ce manifeste devrait couvrir cette campagne`,
          )
        }
        const dispatch = await dispatchModelCall(handle, {
          model_call_id: modelCallId,
          idempotency_key: `idem-${modelCallId}`,
          budget_id: budgetId,
          reservation_id: reservation.reservation_id,
          provider,
          request: { campaign_id: campaignId, trajectory_key: plan.trajectory_key, period_index: i },
          tariff,
        })
        if (dispatch.status !== 'SETTLED') {
          throw new Error(
            `bench pilot-conduct : l'appel modèle ${modelCallId} n'a pas été réglé (status=${dispatch.status})`,
          )
        }

        persistPeriod(db, campaignId, plan.trajectory_key, i, [modelCallId])
        totalSoFar += 1
      }
    }

    const persistedTrajectories = readPersistedTrajectories(db, campaignId)
    const persistedPeriods = readPersistedPeriods(db, campaignId)
    const tokenReport = await buildTokenReport(handle, persistedPeriods)

    const periodsByTrajectory = new Map<string, number>()
    for (const p of persistedPeriods) {
      periodsByTrajectory.set(p.trajectory_key, (periodsByTrajectory.get(p.trajectory_key) ?? 0) + 1)
    }

    return {
      schema: 'bench.pilot_conduct.result/1',
      campaign_id: campaignId,
      trajectory_count: trajectoryCount(manifest),
      period_count: periodCount(manifest),
      periods_persisted: persistedPeriods.length,
      ready: true,
      missing_prerequisites: [],
      interrupted,
      budget: effectiveBudget(manifest),
      // T60 (ADR-017:L33) -- meme champ que la branche claude-cli, pour un
      // rapport uniforme quel que soit `--provider` ; le fournisseur factice
      // n'invoque jamais la CLI `claude`, mais le manifeste peut toujours
      // porter `model.effort`.
      effort: effort ?? null,
      trajectories: persistedTrajectories.map((t) => ({
        trajectory_key: t.trajectory_key,
        parent_project_id: t.parent_project_id,
        scenario_id: t.scenario_id,
        configuration_id: t.configuration_id,
        periods_persisted: periodsByTrajectory.get(t.trajectory_key) ?? 0,
      })),
      periods: persistedPeriods.map((p) => ({
        trajectory_key: p.trajectory_key,
        period_index: p.period_index,
        model_call_ids: p.model_call_ids,
      })),
      token_report: tokenReport,
    }
  } finally {
    await closeStore(handle)
  }
}
