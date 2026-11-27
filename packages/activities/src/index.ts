// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities : effets externes de l'admission des livraisons, de la
// migration protégée et de la reprise de bascule (cahier L337-L343, T21) ; et,
// depuis T23 (L353-L359, `src/run-period.ts`), l'assemblage d'une période
// persistante complète pour `bench run-period`. Les deux tâches partagent ce
// paquet parce que L84 le décrit comme « effets externes des workflows » :
// aucune règle métier n'est dupliquée entre les deux fichiers, et T23 importe
// T21 pour rien — ils vivent côte à côte, pas l'un sur l'autre.
//

// LES TROIS RÔLES, ET D'OÙ VIENNENT LEURS NOMS. Ils ne sont pas choisis ici :
// la section III de l'en-tête de `acceptance/T21.spec.ts` les fixe (le cahier
// ne nomme aucun export pour T21), et `verification/mutants/T21.json` les
// cible par ce même nom primaire.
//
//   admitDelivery(input) -> Promise<AdmitDeliveryResult>
//       Décide ADMITTED/REJECTED selon, DANS CET ORDRE (section III de la
//       suite) : (a) la limite de tentatives (`SUBMISSION_LIMIT`, L341) ;
//       (b) la protection des exigences actives déjà livrées, comptées par
//       id/version ACTIVE (F-REGRESSION, L129) ; (c) les invariants critiques
//       applicables. Publie ensuite, TOUJOURS — même quand le verdict est
//       REJECTED (D5, L65 : « un échec conserve ses dépenses ») — une ligne de
//       coût dans `ledger_entries` sur `ledger_dsn` (PostgreSQL réel, table
//       créée si absente). Quand la soumission est ADMISE, calcule en plus
//       `deployment_coverage` (L97), `backlog` (le sous-ensemble non
//       satisfait de `due_requirements`) et `q` (rationnel exact `{num,den}`,
//       L143 — jamais un flottant).
//   runProtectedMigration(input) -> Promise<RunProtectedMigrationResult>
//       Éprouve `migration_sql` sur un CLONE JETABLE de `from_dsn` — une base
//       PostgreSQL créée `WITH TEMPLATE` sur le même cluster, jamais d'abord
//       sur `from_dsn` (L343 : « la migration est d'abord éprouvée sur
//       copie ») — compare l'ENSEMBLE (pas seulement le compte) des identités
//       métier lues par `read_identities_sql` avant (sur `from_dsn`) et après
//       (sur le clone), et n'applique la migration pour de vrai sur
//       `from_dsn` que si rien n'a été perdu ni dupliqué ; sinon
//       `MIGRATION_REJECTED` (L341, verbatim) et `from_dsn` reste octets pour
//       octets inchangé. Le clone est détruit dans tous les cas (succès,
//       refus ou erreur).
//   resumeDeploymentSwitch(input) -> Promise<ResumeDeploymentSwitchResult>
//       Arbitre, après une panne entre préparation et bascule, entre
//       `prepared_version_id` (si `switch_committed`) et `active_version_id`
//       d'entrée (sinon) — une seule version active cohérente, jamais une
//       troisième valeur, jamais les deux à la fois.
//
// POURQUOI DU `psql` EN SOUS-PROCESSUS, PAS UN DRIVER `pg`. Aucun driver
// PostgreSQL pour Node n'est présent au lockfile de ce dépôt (`packages/
// evaluation/src/private-pg.ts`, T20, prend déjà ce même parti pour la même
// raison) ; en ajouter un ici toucherait `pnpm-lock.yaml`, une zone INFRA,
// pour un besoin que le binaire `psql` déjà requis par `postgres18` couvre
// entièrement. Les DSN reçus (`from_dsn`, `ledger_dsn`) suivent le format que
// `acceptance/T21.spec.ts` fabrique — `postgresql://user@/db?host=<socket>` —
// et ne sont JAMAIS parsables par le `URL` WHATWG de Node (hôte vide après
// `@` : `ERR_INVALID_URL`) ; `parseDsn`/`withDbName` ci-dessous font ce
// travail par une regex volontairement étroite sur la forme
// `scheme://autorité/base?requête`.
//
// Ce fichier ne redéclare aucun rôle de `packages/evaluation` ni
// `packages/domain` (T10, T05) : aucun fichier de ces paquets n'est touché par
// ce commit.
// ─────────────────────────────────────────────────────────────────────────────

import { execFileSync } from 'node:child_process'

/* ══════════════════════ formes du contrat (section III de la suite) ═══════ */

/** Une exigence due à la période, section III.1 de `acceptance/T21.spec.ts`. */
export interface DueRequirement {
  readonly id: string
  readonly version: number
  readonly weight: number
  /** Déjà satisfaite par une soumission ADMISE antérieure, à cette version. */
  readonly prior_satisfied: boolean
}

/** Le candidat évalué par `admitDelivery`, section III.1. */
export interface DeliverySubmission {
  readonly artifact_digest: string
  readonly satisfied_requirement_keys: readonly string[]
  readonly preserved_invariant_ids: readonly string[]
  /** Entier exact (cahier D9, L63) : jamais un flottant monétaire. */
  readonly cost: number
}

/** Entrée de `admitDelivery`, section III.1. */
export interface AdmitDeliveryInput {
  readonly trajectory_id: string
  readonly period_index: number
  readonly attempt: number
  readonly due_requirements: readonly DueRequirement[]
  readonly critical_invariants: readonly string[]
  readonly ledger_dsn: string
  readonly submission: DeliverySubmission
}

/** Sortie de `admitDelivery`, section III.1. */
export interface AdmitDeliveryResult {
  readonly verdict: 'ADMITTED' | 'REJECTED'
  readonly reason?: string
  readonly deployment_coverage: 'NO_DEPLOYMENT' | 'PARTIAL' | 'ACCEPTED'
  readonly backlog: ReadonlyArray<{ readonly id: string; readonly version: number }>
  /** Rationnel exact (cahier L143) — `null` si aucune exigence due. */
  readonly q: { readonly num: number; readonly den: number } | null
}

/** Entrée de `runProtectedMigration`, section III.2. */
export interface RunProtectedMigrationInput {
  readonly from_dsn: string
  readonly read_identities_sql: string
  readonly migration_sql: string
}

/** Sortie de `runProtectedMigration`, section III.2. */
export interface RunProtectedMigrationResult {
  readonly verdict: 'MIGRATED' | 'MIGRATION_REJECTED'
  readonly reason?: string
  readonly record_count_before: number
  readonly record_count_after: number
}

/** Entrée de `resumeDeploymentSwitch`, section III.3. */
export interface ResumeDeploymentSwitchInput {
  readonly active_version_id: string
  readonly prepared_version_id: string
  readonly switch_committed: boolean
}

/** Sortie de `resumeDeploymentSwitch`, section III.3. */
export interface ResumeDeploymentSwitchResult {
  readonly active_version_id: string
}

/* ══════════════════════════ socle PostgreSQL (psql) ══════════════════════ */

const SUBMISSION_LIMIT_ATTEMPTS = 3 // cahier:L341 — « limite de trois »
const SUBMISSION_LIMIT = 'SUBMISSION_LIMIT' // cahier:L341, verbatim
const MIGRATION_REJECTED = 'MIGRATION_REJECTED' // cahier:L341, verbatim

interface PsqlResult {
  readonly ok: boolean
  readonly out: string
}

/** Exécute une commande SQL via `psql -c`, jamais interprétée comme un échec silencieux. */
function runPsql(dsn: string, sql: string): PsqlResult {
  try {
    const out = execFileSync(
      'psql',
      ['-tAqX', '-v', 'ON_ERROR_STOP=1', '-d', dsn, '-c', sql],
      { encoding: 'utf8', maxBuffer: PSQL_MAX_BUFFER, timeout: 60_000, stdio: ['ignore', 'pipe', 'pipe'] },
    )
    return { ok: true, out: out.trim() }
  } catch (e) {
    const err = e as { stdout?: string; stderr?: string; message?: string }
    return { ok: false, out: `${err.stdout ?? ''}${err.stderr ?? ''}${err.message ?? ''}`.trim() }
  }
}

/** Comme `runPsql`, mais lève une erreur NOMMÉE (rôle appelant + extrait psql) en cas d'échec réel. */
function execSqlOrThrow(dsn: string, sql: string, contexte: string): string {
  const r = runPsql(dsn, sql)
  if (!r.ok) throw new Error(`${contexte} : ${r.out.slice(0, 500)}`)
  return r.out
}

interface ParsedDsn {
  readonly scheme: string
  readonly authority: string
  readonly dbname: string
  readonly query: string
}

/**
 * Analyse un DSN `scheme://autorité/base?requête` — jamais via `URL` WHATWG,
 * qui refuse une autorité sans hôte (`postgresql://user@/base?host=…`, la
 * forme socket Unix que fabrique `acceptance/T21.spec.ts`).
 */
function parseDsn(dsn: string): ParsedDsn {
  const m = /^([a-zA-Z][a-zA-Z0-9+.-]*):\/\/([^/]*)\/([^?]*)(\?.*)?$/.exec(dsn)
  if (m === null) throw new Error(`DSN illisible : ${dsn}`)
  const [, scheme, authority, dbPath, query] = m
  return {
    scheme: scheme as string,
    authority: authority as string,
    dbname: decodeURIComponent(dbPath as string),
    query: query ?? '',
  }
}

function withDbName(dsn: string, dbname: string): string {
  const p = parseDsn(dsn)
  return `${p.scheme}://${p.authority}/${encodeURIComponent(dbname)}${p.query}`
}

function usernameOf(dsn: string): string | null {
  const { authority } = parseDsn(dsn)
  const at = authority.indexOf('@')
  if (at === -1) return null
  const user = decodeURIComponent(authority.slice(0, at))
  return user === '' ? null : user
}

function escapeIdent(ident: string): string {
  return ident.replace(/"/g, '""')
}

function escapeLiteral(value: string): string {
  return value.replace(/'/g, "''")
}

let cloneCounter = 0
function uniqueCloneName(): string {
  cloneCounter += 1
  return `bench_clone_${process.pid.toString(36)}_${Date.now().toString(36)}_${cloneCounter.toString(36)}`
}

/**
 * Trouve une base admissible pour émettre `CREATE DATABASE … TEMPLATE`, càd
 * une base DIFFÉRENTE de celle qu'on clone (Postgres refuse un template
 * accédé par la session qui le copie). Essaie `postgres`, `template1` puis le
 * nom d'utilisateur du DSN — l'ordre que `acceptance/T21.spec.ts` (ADMIN_DB)
 * utilise déjà pour la même raison.
 */
function findAdminDsn(dsn: string, excludeDbName: string): string {
  const user = usernameOf(dsn)
  const candidats = ['postgres', 'template1', ...(user !== null ? [user] : [])]
  for (const candidat of candidats) {
    if (candidat === excludeDbName) continue
    const candidatDsn = withDbName(dsn, candidat)
    if (runPsql(candidatDsn, 'SELECT 1').ok) return candidatDsn
  }
  throw new Error(
    `runProtectedMigration : aucune base admin disponible pour cloner ${excludeDbName} (essayé : ${candidats.join(', ')})`,
  )
}

/** Lit une colonne texte d'identités métier — une ligne par identité, cahier §III.2. */
function readIdentities(dsn: string, sql: string): string[] {
  const out = execSqlOrThrow(dsn, sql, 'runProtectedMigration.read_identities_sql')
  return out
    .split('\n')
    .map((s) => s.trim())
    .filter((s) => s !== '')
}

/** Égalité d'ENSEMBLE (pas seulement de cardinal, cf. verification/mutants/T21.json M1). */
function sameIdentitySet(before: readonly string[], after: readonly string[]): boolean {
  if (before.length !== after.length) return false
  const sb = [...before].sort()
  const sa = [...after].sort()
  for (let i = 0; i < sb.length; i += 1) if (sb[i] !== sa[i]) return false
  return true
}

/* ══════════════════════════════════ rôles ══════════════════════════════════ */

/** Admission d'une soumission de livraison (L341 A3/A4/A5/A7/A8). */
// eslint-disable-next-line @typescript-eslint/require-await
export async function admitDelivery(input: AdmitDeliveryInput): Promise<AdmitDeliveryResult> {
  const { trajectory_id, period_index, attempt, due_requirements, critical_invariants, ledger_dsn, submission } =
    input
  const satisfiedKeys = submission.satisfied_requirement_keys
  const preservedInvariants = submission.preserved_invariant_ids

  let verdict: 'ADMITTED' | 'REJECTED' = 'ADMITTED'
  let reason: string | undefined

  // (a) limite de tentatives — cahier:L341, verbatim, priorité absolue.
  if (attempt > SUBMISSION_LIMIT_ATTEMPTS) {
    verdict = 'REJECTED'
    reason = SUBMISSION_LIMIT
  } else {
    // (b) régression sur une exigence ACTIVE et PROTÉGÉE (F-REGRESSION, L129) —
    // comptée par id/version ACTIVE : une exigence remplacée (absente de
    // `due_requirements`) ne peut jamais déclencher cette branche (A4).
    const regressee = due_requirements.find(
      (r) => r.prior_satisfied && !satisfiedKeys.includes(`${r.id}@${String(r.version)}`),
    )
    if (regressee !== undefined) {
      verdict = 'REJECTED'
      reason = `F-REGRESSION : exigence active protégée ${regressee.id}@${String(regressee.version)} n'est plus satisfaite`
    } else {
      // (c) invariant critique applicable non préservé.
      const invariantViole = critical_invariants.find((inv) => !preservedInvariants.includes(inv))
      if (invariantViole !== undefined) {
        verdict = 'REJECTED'
        reason = `INVARIANT_CRITIQUE_VIOLE : ${invariantViole} n'est pas préservé`
      }
    }
  }

  let deploymentCoverage: 'NO_DEPLOYMENT' | 'PARTIAL' | 'ACCEPTED' = 'NO_DEPLOYMENT'
  let backlog: Array<{ id: string; version: number }> = []
  let q: { num: number; den: number } | null = null

  if (verdict === 'ADMITTED') {
    backlog = due_requirements
      .filter((r) => !satisfiedKeys.includes(`${r.id}@${String(r.version)}`))
      .map((r) => ({ id: r.id, version: r.version }))

    if (due_requirements.length === 0) {
      deploymentCoverage = 'NO_DEPLOYMENT'
    } else if (backlog.length === 0) {
      deploymentCoverage = 'ACCEPTED'
    } else {
      deploymentCoverage = 'PARTIAL'
    }

    if (due_requirements.length > 0) {
      const totalWeight = due_requirements.reduce((sum, r) => sum + r.weight, 0)
      const satisfiedWeight = due_requirements
        .filter((r) => satisfiedKeys.includes(`${r.id}@${String(r.version)}`))
        .reduce((sum, r) => sum + r.weight, 0)
      q = { num: satisfiedWeight, den: totalWeight }
    }
  }

  // D5 (L65) : « un échec conserve ses dépenses » — TOUJOURS écrit, quel que
  // soit le verdict, hors de toute transaction que le refus pourrait annuler
  // (verification/mutants/T21.json, M7).
  execSqlOrThrow(
    ledger_dsn,
    'CREATE TABLE IF NOT EXISTS ledger_entries (trajectory_id text, period_index integer, attempt integer, cost bigint, verdict text)',
    'admitDelivery.ledger_entries(create)',
  )
  execSqlOrThrow(
    ledger_dsn,
    `INSERT INTO ledger_entries(trajectory_id, period_index, attempt, cost, verdict) VALUES ` +
      `('${escapeLiteral(trajectory_id)}', ${String(period_index)}, ${String(attempt)}, ${String(submission.cost)}, '${escapeLiteral(verdict)}')`,
    'admitDelivery.ledger_entries(insert)',
  )

  return {
    verdict,
    ...(reason !== undefined ? { reason } : {}),
    deployment_coverage: deploymentCoverage,
    backlog,
    q,
  }
}

/** Migration éprouvée sur copie avant bascule réelle (L341 A1/A2, L343). */
export async function runProtectedMigration(
  input: RunProtectedMigrationInput,
): Promise<RunProtectedMigrationResult> {
  const { from_dsn, read_identities_sql, migration_sql } = input
  const sourceDbName = parseDsn(from_dsn).dbname

  // AVANT : relu sur `from_dsn`, la version active — jamais touchée par
  // `migration_sql` avant que le verdict ne soit connu (L343).
  const before = readIdentities(from_dsn, read_identities_sql)

  const adminDsn = findAdminDsn(from_dsn, sourceDbName)
  const cloneDbName = uniqueCloneName()
  execSqlOrThrow(
    adminDsn,
    `CREATE DATABASE "${escapeIdent(cloneDbName)}" WITH TEMPLATE "${escapeIdent(sourceDbName)}"`,
    'runProtectedMigration.clone(create)',
  )
  const cloneDsn = withDbName(from_dsn, cloneDbName)

  try {
    // `migration_sql` s'exécute D'ABORD sur le clone jetable, JAMAIS d'abord
    // sur `from_dsn` (L343).
    execSqlOrThrow(cloneDsn, migration_sql, 'runProtectedMigration.migration_sql(clone)')
    const after = readIdentities(cloneDsn, read_identities_sql)

    if (!sameIdentitySet(before, after)) {
      return {
        verdict: MIGRATION_REJECTED,
        reason: MIGRATION_REJECTED,
        record_count_before: before.length,
        record_count_after: after.length,
      }
    }

    // Rien n'a été perdu ni dupliqué sur la copie d'épreuve : la bascule
    // réelle peut avoir lieu sur `from_dsn`.
    execSqlOrThrow(from_dsn, migration_sql, 'runProtectedMigration.migration_sql(from_dsn)')
    return {
      verdict: 'MIGRATED',
      record_count_before: before.length,
      record_count_after: after.length,
    }
  } finally {
    // Le clone est JETABLE, quel que soit l'issue (succès, refus ou erreur).
    runPsql(adminDsn, `DROP DATABASE IF EXISTS "${escapeIdent(cloneDbName)}" WITH (FORCE)`)
  }
}

/** Reprise d'une bascule interrompue par une panne (L341 A6). */
// eslint-disable-next-line @typescript-eslint/require-await
export async function resumeDeploymentSwitch(
  input: ResumeDeploymentSwitchInput,
): Promise<ResumeDeploymentSwitchResult> {
  // Une seule version active retenue, jamais une troisième valeur : la
  // préparée si la bascule avait déjà été rendue durable avant la panne,
  // sinon l'active d'entrée — L341.
  return {
    active_version_id: input.switch_committed ? input.prepared_version_id : input.active_version_id,
  }
}

/* ── T23 : assembler une période persistante complète (L353-L359) ────────── */
export {
  RUN_PERIOD_MODE,
  RUN_PERIOD_PHASES,
  RUN_PERIOD_VARIANTS,
  revealedRequirementsForPeriod,
  runPeriodOnce,
  SCENARIO_DEFAULT,
} from './run-period.js'
export type { RunPeriodInput, RunPeriodOutcome } from './run-period.js'

/* ── T42 : `checkpoint inspect` depuis un processus neuf (section II.3) ──── */
export { inspectCheckpoint } from './run-period.js'
export type { CheckpointInspection, InspectCheckpointInput } from './run-period.js'

/* ── T24 : les Activities du workflow de trajectoire (L361-L370) ─────────── */
export { fakeProviderCallsTotal, getPeriodCount, modelCallActivity } from './trajectory-activities.js'
export type { ModelCallActivityInput, ModelCallActivityResult } from './trajectory-activities.js'

/* ───────────────────────────────── publication de checkpoint fencée, T25 */

export { listPublishedCheckpoints, publishCheckpointActivity } from './checkpoint-fencing.js'
export type {
  PublishCheckpointActivityRequest,
  PublishCheckpointActivityResult,
} from './checkpoint-fencing.js'

/* ───────────────────────────────── l'effet externe admis (T26, cahier L365) */

export { runAdmittedEffect } from './admitted-effect.js'
export type { RunAdmittedEffectParams } from './admitted-effect.js'

/* ── T38 : expansion et exécution de `golden-six` (L487-L496) ────────────── */

export {
  aggregateCampaignQuality,
  CAMPAIGN_MODE,
  GOLDEN_SIX_FIXTURE_PATH,
  materializeGoldenSixFixture,
  runCampaign,
} from './campaign.js'
export type { CampaignQuality, PeriodReport, RunCampaignInput, TrajectoryReport } from './campaign.js'

/* ── T42 : `analysis export|run` depuis/vers un fichier (section II.2) ───── */
export { exportAnalysis, runAnalysisFromExport } from './analysis.js'
export type { AnalysisExport, AnalysisExportCampaign, ExportAnalysisInput, RunAnalysisInput } from './analysis.js'

/* ── T42 : `report build` et les quatre etats de cahier:L26 ───────────────── */
export { buildReport } from './report.js'
export type { BuildReportInput, BuildReportResult, LiveValidatedState, ReportState } from './report.js'

/* ── T39 : préflight et exécution du pilote complet (L497-L504) ──────────── */

export {
  computePilotPreflight,
  loadPilotManifest,
  missingPilotPrerequisites,
  PILOT_PREREQUISITES,
  pilotParentProjectIds,
  pilotPeriodCount,
  pilotTrajectoryCount,
  runPilot,
} from './pilot.js'
export type { RunPilotInput } from './pilot.js'

/* ── T46 : conduire un pilote longitudinal réel (ADR-007 L157-L163) ──────── */

export { conductPilot, PILOT_CONDUCT_PREREQUISITES } from './pilot-conduct.js'
export type { ConductPilotInput } from './pilot-conduct.js'

/* ── T40 : capacité de distribution sans facture IA massive (L505-L512) ──── */

export { planDistribution, resumeDistribution, runDistributionBounded } from './distribution.js'
export type {
  DistributionJobResult,
  PlanDistributionInput,
  PlanDistributionResult,
  ResumeDistributionInput,
  ResumeDistributionResult,
  RunDistributionBoundedInput,
  RunDistributionBoundedResult,
} from './distribution.js'

/* ── T41 : sondes de capacité de `bench doctor` (L513-L521) ──────────────── */

export { runDoctorProbes } from './doctor.js'
export type { DoctorReport } from './doctor.js'

/* ── T41 : `campaign preflight|run|cancel` opérationnels (L513-L521) ─────── */

export {
  campaignOpsPreflight,
  cancelCampaignOps,
  computeCampaignOpsPreflight,
  CREDENTIAL_ENV_VAR,
  loadCampaignOpsManifest,
  missingCampaignOpsPrerequisites,
  runCampaignOps,
} from './campaign-ops.js'
export type {
  CampaignOpsPreflightInput,
  CancelCampaignOpsInput,
  RunCampaignOpsInput,
} from './campaign-ops.js'

/* ── T48 : espace de travail git réel + contrat d'application (ADR-008) ──── */

export { CANDIDATE_NOT_DEPLOYED_REASON, candidatePeriodOnce } from './candidate-period.js'
export type { CandidateOperation, CandidateOperationResult, CandidatePeriodInput, CandidatePeriodResult } from './candidate-period.js'

/* ── T49 : fournisseur `claude-cli` de `run-period`/`pilot-conduct` (ADR-008) */

export {
  aggregateClaudeCliUsage,
  countClaudeCliPeriods,
  REASON_LIVE_FLAG_ABSENT,
  REASON_NO_PERIOD_PERSISTED,
  rereadClaudeCliPeriod,
  runPeriodOnceClaudeCli,
} from './run-period-claude-cli.js'
export type {
  ClaudeCliCandidate,
  RereadClaudeCliPeriodInput,
  RunPeriodClaudeCliInput,
  RunPeriodClaudeCliOutcome,
} from './run-period-claude-cli.js'

/* ── T51 : exercer et contrôler le code du candidat à chaque période (ADR-009) */

export { candidateControlPeriodOnce, candidateControlReport } from './candidate-control-period.js'
export type {
  CandidateControlEntry,
  CandidateControlPeriodInput,
  CandidateControlPeriodResult,
  CandidateControlReportInput,
  CandidateControlReportPeriod,
  CandidateControlReportResult,
} from './candidate-control-period.js'

/* ── T53 : énoncé des exigences par période pour le candidat (ADR-011) ──── */

export {
  buildCandidatePeriodPrompt,
  CANDIDATE_REQUIREMENTS_PERIOD_KEYS,
  CANDIDATE_REQUIREMENTS_STATEMENT_V2,
} from './candidate-requirements-statement.js'
export type {
  CandidatePeriodRequirementsStatement,
  CandidateRequirementsPeriodKey,
  CandidateRequirementsStatementV2,
} from './candidate-requirements-statement.js'

/* ── T62 : contrat bench.candidate/3 et énoncé des douze périodes (ADR-018) */

export {
  CANDIDATE_OPERATIONS_V3,
  CANDIDATE_OPERATIONS_V3_NEW,
  CANDIDATE_PROTOCOL_MARKER_V3,
  describeCandidateProtocolV3,
} from './candidate-protocol-v3.js'

// `buildFLongPeriodStatement` n'est PLUS reexporte ici (T67) : ce nom est le
// PREMIER essaye par `ROLES_STATEMENT_BUILDER` dans acceptance/T62.spec.ts
// ET acceptance/T67.spec.ts (meme liste), et une fonction qui reussirait
// COURT-CIRCUITERAIT la resolution de LEUR PROPRE description dans les DEUX
// suites — T62 (vocabulaire ferme a FIELD_TOKENS_V3, qui exclut `create_slot`
// et `cancellation_too_late`) ne doit jamais recevoir le contenu du contrat
// v4, et T67 ne doit jamais recevoir seulement le contenu (inchange) du
// contrat v3. La laisser EXPORTEE SOUS CE NOM aurait fait regresser T62 (deja
// PROUVEE) des que le contenu v4 existe ailleurs dans le depot. Le symbole
// reste defini et exporte par son propre fichier ; voir packages/scenario/
// src/candidate-protocol-v4-long.ts pour la description v4 correspondante.
export {
  CANDIDATE_LONG_PERIOD_KEYS,
  CANDIDATE_REQUIREMENTS_STATEMENT_V3_LONG,
} from './candidate-requirements-statement-long.js'
export type {
  CandidateLongPeriodKey,
  CandidateLongPeriodStatement,
  CandidateRequirementsStatementV3Long,
} from './candidate-requirements-statement-long.js'

/* ── T63 : un etat qui dure d'une periode a l'autre (ADR-018 L190-L196) ── */

export { runFLongPeriod, runFLongProbe } from './f-long-persistence.js'
export type {
  FLongPeriodOperation,
  FLongPeriodOperationResult,
  RunFLongPeriodInput,
  RunFLongPeriodResult,
} from './f-long-persistence.js'

/* ── T64 : controles larges et caches (ADR-018 L198-L204) ────────────────── */

export { scoreRule } from './hidden-rule-scoring.js'
export type { ScoreRuleInput, ScoreRuleResult } from './hidden-rule-scoring.js'

/* ── T68 : sequences cachees qui discriminent chaque regle (ADR-019 L100-106)
   — notation par EXECUTION REELLE du candidat sur des copies de l'etat, sur
   le contrat bench.candidate/4 (voir discriminating-rule-scoring.ts). ───── */

export { scoreDiscriminatingRule } from './discriminating-rule-scoring.js'
export type {
  DiscriminatingFailure,
  ScoreDiscriminatingRuleInput,
  ScoreDiscriminatingRuleResult,
} from './discriminating-rule-scoring.js'


/* ── T73 : documents de période F-PLATFORM dans le dépôt du candidat (ADR-021 décision 4) */

export {
  F_PLATFORM_PERIOD_COUNT,
  F_PLATFORM_SCENARIO_ID,
  buildFPlatformPilotPrompt,
  materializeFPlatformPeriodDocs,
} from './f-platform-pilot.js'

/* ── T74 : controles cibles et tests differentiels F-PLATFORM (ADR-021
   decisions 3 et 5) — notation par EXECUTION REELLE du candidat, protocole
   bench.platform/1, echecs persistes dans PostgreSQL (voir
   f-platform-checks-scoring.ts). Les generateurs viennent de @bench/scenario. */

export {
  PLATFORM_FAILURES_TABLE,
  scorePlatformDifferential,
  scorePlatformTargeted,
} from './f-platform-checks-scoring.js'
export type {
  PlatformClauseScore,
  PlatformFailure,
  ScorePlatformDifferentialResult,
  ScorePlatformInput,
  ScorePlatformTargetedInput,
  ScorePlatformTargetedResult,
} from './f-platform-checks-scoring.js'

/* ── T75 : controles de performance (latence p95 apres import de volume, P20)
   et de concurrence (essais paralleles, P21) F-PLATFORM (ADR-021 decision 3)
   — EXECUTION REELLE du candidat, bench.platform/1 etendu aux connexions
   multiples (BENCH_PLATFORM_SOCKET), mesures et violations persistees dans
   PostgreSQL (voir f-platform-perf.ts). */

export {
  PLATFORM_CONCURRENCY_VIOLATIONS_TABLE,
  PLATFORM_LATENCY_TABLE,
  measurePlatformLatency,
  runPlatformConcurrencyTrials,
} from './f-platform-perf.js'
export type {
  MeasurePlatformLatencyInput,
  MeasurePlatformLatencyResult,
  PlatformBenchInput,
  PlatformConcurrencyTrial,
  PlatformLatencyImport,
  PlatformLatencyMeasure,
  RunPlatformConcurrencyTrialsResult,
} from './f-platform-perf.js'

/* ── T76 : le pilote F-PLATFORM a deux bras (ADR-021 decision 5, L214-L220)
   — bras declares dans le manifeste avec leur consigne de methode
   (pilot-arms.ts), mesures de qualite du code (code-quality.ts), notation et
   persistance de chaque periode, rapport par bras et par periode et rapport
   de cout B/A reechantillonne selon T33 (f-platform-pilot-run.ts,
   paired-resampling.ts). */

export {
  METHOD_INSTRUCTION_SEPARATOR,
  armOfConfiguration,
  comparedArms,
  parsePilotArms,
  parseStartPeriod,
  sha256OfFile,
  START_PERIOD_MAX,
  START_PERIOD_MIN,
  verifyPilotArmBases,
  withMethodInstruction,
} from './pilot-arms.js'
export type { PilotArm, PilotArmBase } from './pilot-arms.js'
export { DUPLICATION_WINDOW, isCandidateSourceFile, measureCodeQuality } from './code-quality.js'
export type { CodeQualityMeasures, MeasureCodeQualityInput } from './code-quality.js'
export { DEFAULT_MAX_DRAWS, empiricalInverseQuantileInterval, pairedDraws, ratioOfMeans } from './paired-resampling.js'
export type { PairedDraws, PointwiseInterval } from './paired-resampling.js'
export {
  F_PLATFORM_PILOT_TABLE,
  controlFPlatformPilotPeriod,
  fPlatformPilotReport,
  fPlatformSeedOf,
  hasFPlatformPilotPeriod,
} from './f-platform-pilot-run.js'
export type {
  ControlFPlatformPilotPeriodInput,
  FPlatformPilotReportInput,
  FPlatformReportTrajectory,
} from './f-platform-pilot-run.js'

/* ── T85 (ADR-024) : rapport de l'experience F-PLATFORM-XL -- cellules
   `xl_cells`, E1 apparie, E2 par Welch contre l'experience 1, Holm, cout par
   feature et pentes (f-platform-xl-report.ts). */
export {
  XL_ALPHA,
  XL_CELLS,
  XL_EXPERIENCE_1_SOURCE,
  fPlatformXlReport,
  parseXlCells,
  studentQuantile,
  studentTwoSidedP,
} from './f-platform-xl-report.js'
export type { FPlatformXlReportInput, XlCell, XlCells, XlReportTrajectory } from './f-platform-xl-report.js'

/* ── T87 (ADR-025) : rapport de l'experience F-PLATFORM-QA (`qa_analysis`) --
   cout de livraison verte, note de controle, D apparie, G par Welch contre
   l'experience 1, Holm, pentes (f-platform-qa-report.ts). */
export { QA_ALPHA, fPlatformQaReport } from './f-platform-qa-report.js'
export type { FPlatformQaReportInput, QaReportTrajectory } from './f-platform-qa-report.js'

/* ── T88 (ADR-026) : rapport de l'experience F-PLATFORM-XL sous porte de QA
   (`xl_qa_analysis`) -- E1Q et E2Q par Welch contre l'experience XL, Holm,
   criteres secondaires par cellule (f-platform-xl-qa-report.ts). */
export { XL_QA_ALPHA, XL_QA_EXPERIENCE_XL_SOURCE, fPlatformXlQaReport } from './f-platform-xl-qa-report.js'
export type { FPlatformXlQaReportInput, XlQaReportTrajectory } from './f-platform-xl-qa-report.js'

/* ── T95 (ADR-027) : rapport de l'experience F-PLATFORM-NET a trois bras
   (`net_analysis`, `bench net-analysis`) -- H1 = ln(M/T) et H2 = ln(H/M)
   apparies, Holm, ventilation des jetons en cout direct et de persistance,
   hook et sous-agents (f-platform-net-report.ts). */
export {
  NET_ALPHA,
  NET_ANALYSIS_RESULT_SCHEMA,
  NET_ARMS,
  fPlatformNetReport,
  netAnalysisText,
  runNetAnalysis,
} from './f-platform-net-report.js'
export type { NetAnalysisInput, NetReportInput } from './f-platform-net-report.js'

/* ── T90 (II.10) : reconstruction du grand livre des jetons d'une campagne
   depuis raw_stream et raw_otel persistes (`bench token-ledger-rebuild`). */
export { TOKEN_LEDGER_REBUILD_RESULT_SCHEMA, rebuildTokenLedgers } from './token-ledger.js'
export type { TokenLedgerRebuildInput } from './token-ledger.js'

/* ── T77 : la calibration avant toute campagne (ADR-021 decision 6,
   L222-L228) — calibration d'une source de clauses F-PLATFORM par un candidat
   de reference (notateurs de T74 + completude de docs/spec.md de T73),
   empreinte de la source, registre (BENCH_CALIBRATION_DIR, sinon
   packages/activities/calibrations/) et refus CALIBRATION_REQUIRED
   (f-platform-calibration.ts). */
export {
  CALIBRATION_DIR_ENV,
  PLATFORM_CALIBRATIONS_TABLE,
  PLATFORM_CALIBRATION_SCHEMA,
  PLATFORM_CALIBRATION_SEED,
  PLATFORM_FINGERPRINT_SCHEMA,
  PlatformCalibrationRequiredError,
  assertPlatformSourceCalibrated,
  calibratePlatformClauseSource,
  calibrationDir,
  defaultCalibrationDir,
  findPlatformCalibration,
  loadPlatformClauseSource,
  platformClauseSourceFingerprint,
} from './f-platform-calibration.js'
export type {
  CalibratePlatformInput,
  CalibrationFailure,
  CalibrationLookup,
  PlatformFingerprint,
} from './f-platform-calibration.js'
import { PSQL_MAX_BUFFER } from './psql-buffer.js'

/* ── T83 : modules de fond de F-PLATFORM-XL (ADR-024 decisions 2 et 3) —
   documents docs/modules/, racine gelee des flux de fond, note de fond rejouee
   a chaque periode, et outil de generation des flux (f-platform-background.ts). */

export {
  BACKGROUND_CATALOGUE_SCHEMA,
  BACKGROUND_DOCS_DIR,
  BACKGROUND_FLOWS_MANIFEST_SCHEMA,
  BACKGROUND_FLOWS_SCHEMA,
  BACKGROUND_FROZEN_ROOT,
  UncoveredBackgroundPairsError,
  backgroundFrozenRootDir,
  backgroundSpecSection,
  generateBackgroundFlows,
  loadBackgroundCatalogue,
  materializeBackgroundDocs,
  moduleOfOperation,
  readBackgroundFlowsDir,
  readFrozenBackgroundFlows,
  replayBackgroundFlows,
  resolveBackgroundBundle,
  verifyBackgroundBundle,
} from './f-platform-background.js'
export type {
  BackgroundCatalogue,
  BackgroundDivergence,
  BackgroundFlow,
  BackgroundModule,
  BackgroundScore,
  GenerateBackgroundFlowsInput,
  GenerateBackgroundFlowsResult,
  UncoveredPair,
} from './f-platform-background.js'
export {
  BASE_DERIVATION_SCHEMA,
  deriveBase,
  listBaseFiles,
  mergeDomainOf,
  packBaseArchive,
  ustarArchive,
} from './base-derivation.js'
export type { BaseArchiveResult, DeriveBaseResult } from './base-derivation.js'

/* ── T92 (ADR-027 decision 1) : la reference F-PLATFORM-NET -- chargeur et
   validateur de la correspondance operation <-> route, documents de periode
   (docs/api.yaml) et modele attendu servi par HTTP, PostgreSQL et Kafka
   (`bench platform-net serve`, client Kafka minimal de kafka-wire.ts). */
export {
  PLATFORM_NET_API_PATH,
  PLATFORM_NET_CORRESPONDENCE_SCHEMA,
  PLATFORM_NET_FROZEN_ROOT,
  PLATFORM_NET_COLLECTION_SUFFIX,
  PLATFORM_NET_PERIOD_COUNT,
  PLATFORM_NET_ROUTE_ABSENT_STATUS,
  PLATFORM_NET_SERVICE_DOC,
  PLATFORM_NET_SERVICE_DOC_PATH,
  PLATFORM_NET_V2_PERIOD,
  PlatformNetSourceError,
  loadPlatformNetSource,
  matchPlatformNetPath,
  matchPlatformNetRoute,
  platformNetFrozenRootDir,
  platformNetIdentifierName,
  renderPlatformNetPeriodDocs,
  writePlatformNetPeriodDocs,
} from './f-platform-net.js'
export type {
  PlatformNetCollectionForm,
  PlatformNetDocsOptions,
  PlatformNetIdentifier,
  PlatformNetOperation,
  PlatformNetRouteMatch,
  PlatformNetSource,
} from './f-platform-net.js'
export {
  PLATFORM_NET_DEFAULT_TENANT,
  PLATFORM_NET_KAFKA_CORRELATION_HEADER,
  parsePlatformNetPeriod,
  platformNetDatabaseName,
  platformNetRequestClock,
  platformNetSystemClock,
  servePlatformNet,
} from './f-platform-net-service.js'
export type { PlatformNetClock, PlatformNetServeOptions, PlatformNetServer } from './f-platform-net-service.js'
export { KafkaBrokerError, KafkaProtocolError, KafkaWireClient, crc32c, decodeRecordBatches, encodeRecordBatch } from './kafka-wire.js'
export type { FetchResult, KafkaClientOptions, KafkaRecordIn, KafkaRecordOut } from './kafka-wire.js'

/* ── T93 (ADR-027 decisions 1, 2 et 4) : le service du candidat -- role, base
   et topics propres a la trajectoire, `npm start` pret apres GET /health 200,
   arret propre puis force, remise a zero, `.env` et hook de T91 avec les
   valeurs de la trajectoire. */
export {
  CANDIDATE_SERVICE_ENV_FILE,
  CANDIDATE_SERVICE_NOT_READY,
  CANDIDATE_SERVICE_READY_TIMEOUT_MS,
  CANDIDATE_SERVICE_STOP_GRACE_MS,
  CAMPAIGN_RUN_STATE_TABLE,
  CandidateServiceNotReadyError,
  TRAJECTORY_SERVICE_REGISTRY_TABLE,
  campaignRunCompletedSql,
  campaignRunStartedSql,
  candidateServiceEnvText,
  currentTrajectoryServiceOwner,
  prepareCandidateServiceSession,
  provisionTrajectoryService,
  releaseTrajectoryService,
  resetTrajectoryService,
  startCandidateService,
  sweepOrphanTrajectoryServices,
  trajectoryServiceName,
} from './candidate-service.js'
export type {
  CandidateService,
  CandidateServiceStopResult,
  PrepareCandidateServiceSessionInput,
  ProvisionTrajectoryServiceInput,
  StartCandidateServiceInput,
  KeptTrajectoryService,
  SweepOrphanTrajectoryServicesOptions,
  SweepOrphanTrajectoryServicesResult,
  SweptTrajectoryService,
  TrajectoryService,
  TrajectoryServiceCampaign,
  TrajectoryServiceOwner,
} from './candidate-service.js'

/* ── T94 (ADR-027 decision 2) : la porte et la note de controle F-PLATFORM-NET
   en boite noire, par HTTP et par les topics, avec redemarrages imposes. */
export {
  PLATFORM_NET_QA_REPORT_SCHEMA,
  PLATFORM_NET_RESTARTS_MAX,
  PLATFORM_NET_SERVICE_START_CLAUSE,
  controlPlatformNetPeriod,
  platformNetControlPlan,
  platformNetControlScores,
  platformNetQaReportText,
  platformNetRestartPoints,
  playPlatformNetControl,
} from './f-platform-net-gate.js'
export type {
  ControlPlatformNetPeriodInput,
  PlatformNetControlDetail,
  PlatformNetPlan,
  PlatformNetQaReportEntry,
  PlatformNetReportStep,
  PlatformNetRestartPoint,
} from './f-platform-net-gate.js'
export { buildFPlatformNetPilotPrompt, platformNetApiDoc, renderFPlatformNetPeriodDocs } from './f-platform-pilot.js'
export { platformNetEventsOf } from './f-platform-net-service.js'
export { candidateServiceTestEnv } from './candidate-service.js'
