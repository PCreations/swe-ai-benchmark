// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — le fournisseur `claude-cli` de `bench run-period` et
// `bench pilot-conduct` (T49, ADR-008-candidat-reel-par-session-claude-p.md
// L147-L153 ; verification/tasks.extensions.json : T49 est une tache
// d'EXTENSION, pas du cahier).
//
// CE QUE CE FICHIER AJOUTE, ET POURQUOI UN FICHIER SEPARE DE `run-period.ts`.
// `runPeriodOnce` (T23/T45) reste INTACT : aucune de ses lignes n'est
// touchee par ce fichier, ce qui rend la REGRESSION de T49.A5 (le
// fournisseur factice, inchange) vraie PAR CONSTRUCTION plutot que par une
// verification separee — le chemin `--provider fake` ne traverse jamais ce
// module. Ce fichier assemble a la place UNE PERIODE CANDIDATE REELLE :
//
//   REFUS AVANT TOUT APPEL (A6, ADR-008 L98) : sans `--live`, retourne un
//   echec nomme AVANT d'ouvrir PostgreSQL ou de deriver un espace de
//   travail — aucune trace, aucun appel.
//
//   PROMPT (A2) : les exigences REVELEES de CETTE periode SEULEMENT,
//   obtenues par `revealedRequirementsForPeriod` (`./run-period.js`) — LA
//   MEME fonction pure que `runPeriodOnce` emploie pour son propre champ
//   `requirements`, afin que les deux soient BIT-IDENTIQUES pour le meme
//   (scenario, periode). Le marqueur `bench.candidate/1` (T48) est ajoute
//   comme PRESENCE du contrat d'application, jamais comme invocation du
//   protocole NDJSON lui-meme (T49 ne re-exerce pas `candidate-period`, voir
//   acceptance/T49.spec.ts section V). AUCUNE autre donnee n'entre dans le
//   prompt (ni audit, ni controles, ni exigences d'une autre periode) : le
//   danger de fuite (IV.(2) de la suite) est evite PAR CONSTRUCTION — ce
//   fichier ne lit jamais `audit`/`controls`.
//
//   SESSION (A1) : `launchClaudeCliPeriod` (`@bench/agents`, T47) dans un
//   espace de travail git REEL, derive de `--candidate-workspace-root` par
//   le MEME hachage stable que `./candidate-period.ts` (T48) emploie pour sa
//   propre derivation — jamais fourni par l'appelant. Le commit de FIN n'est
//   ecrit QU'APRES que la session a resolu, pour que `git show <commit_sha>`
//   porte reellement ce que la session a ecrit dans ce repertoire.
//
//   PERSISTANCE (A1, A3) : UNE ligne par (campaign_id, period_index) dans
//   `bench_claude_cli_periods`, ECRITE SEULEMENT SI LA SESSION A REUSSI —
//   jamais pour une session en echec, jamais pour un refus `--live`. C'est
//   cette absence d'ecriture, et elle seule, qui rend une periode en echec
//   NI SAUTEE NI DUPLIQUEE : la prochaine tentative relit `MAX(period_index)
//   + 1`, qui n'a pas avance (A3).
//
//   RAPPORT CUMULATIF (A4) : `aggregateClaudeCliUsage` relit CETTE MEME
//   table, jamais un compteur tenu en memoire par le processus qui vient
//   d'ecrire — meme discipline que `buildTokenReport` de `./pilot-conduct.ts`
//   (T46) pour le fournisseur factice.
//
// CE QUE CE FICHIER NE FAIT PAS. Il ne provisionne aucun stockage S3 pour
// l'espace de travail (a la difference de `./candidate-period.ts`, T48) :
// `--candidate-workspace-root` designe ici un repertoire REEL et REUTILISE
// directement d'un appel au suivant (jamais un seau S3), exactement ce que
// `acceptance/T49.spec.ts` observe (section V : « elle ne fixe aucune regle
// de derivation precise [...] seulement qu'il designe un depot git REEL et
// REUTILISABLE entre l'ecriture et la relecture d'UNE MEME periode »). Il
// n'exerce jamais le protocole NDJSON de `candidate-period` (T48) : le code
// ecrit par la session est COMMIS, jamais DEPLOYE ni EXERCE par ce fichier.
// ─────────────────────────────────────────────────────────────────────────────
import { execFileSync } from 'node:child_process'
import { psqlArgsFor, psqlInputFor } from './psql-args.js'
import { createHash, randomUUID } from 'node:crypto'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'

import { launchClaudeCliPeriod } from '@bench/agents'
import type { ClaudeCliPeriodResult, ClaudeCliPeriodUsage, LaunchClaudeCliPeriodOptions } from '@bench/agents'

import { revealedRequirementsForPeriod, SCENARIO_DEFAULT } from './run-period.js'
import {
  describeCandidateProtocolV2,
  describeCandidateProtocolExamplesV2,
  buildCandidateProtocolFormVerificationScriptV2,
  CANDIDATE_PROTOCOL_FORM_VERIFICATION_SCRIPT_FILENAME,
} from './candidate-protocol-v2.js'
import { buildCandidatePeriodPrompt, CANDIDATE_REQUIREMENTS_PERIOD_KEYS } from './candidate-requirements-statement.js'
import { buildFLongPilotPrompt, F_LONG_SCENARIO_ID } from './f-long-pilot.js'
import { restoreWorkspaceFromBase, withMethodInstruction } from './pilot-arms.js'
import { materializeBackgroundDocs } from './f-platform-background.js'
import {
  buildFPlatformNetPilotPrompt,
  buildFPlatformPilotPrompt,
  F_PLATFORM_PERIOD_COUNT,
  F_PLATFORM_SCENARIO_ID,
  materializeFPlatformNetPeriodDocs,
  materializeFPlatformPeriodDocs,
} from './f-platform-pilot.js'
import { prepareCandidateServiceSession, type TrajectoryService } from './candidate-service.js'
import { PSQL_MAX_BUFFER } from './psql-buffer.js'
import {
  buildTokenLedger,
  isStreamJsonOutput,
  openOtlpCollector,
  persistTokenLedger,
  TOKEN_LEDGER_STATUS_RECONCILED,
  tokenLedgerFailureReason,
  writeTelemetrySettings,
} from './token-ledger.js'
import { persistTestHookCalls, prepareCandidateSessionConfig, testHookInstallFor, type TestHookInstall } from './test-hook.js'

/* ══════════════════════════════════ formes du contrat ═══════════════════ */

export interface RunPeriodClaudeCliInput {
  readonly campaignId: string
  readonly postgresDatabase: string
  readonly live: boolean
  readonly model: string
  readonly candidateWorkspaceRoot: string
  readonly scenarioId?: string | undefined
  /** T60 (ADR-017:L28-29) -- transmis litteralement a `launchClaudeCliPeriod`
   *  et persiste avec la periode ; `undefined` quand le manifeste ne porte
   *  pas `model.effort` (comportement de T47/T49 inchange dans ce cas). */
  readonly effort?: string | undefined
  /** T76 (ADR-021 decision 5) -- consigne de methode du bras de la
   *  trajectoire, ajoutee MOT POUR MOT a la fin du prompt de la periode
   *  (`withMethodInstruction`, ./pilot-arms.ts) ; absente ou `null` : prompt
   *  inchange. */
  readonly methodInstruction?: string | null | undefined
  /** T82 (ADR-024 decision 1) -- periode de la PREMIERE session d'une
   *  trajectoire sans session persistee (defaut 1) ; les suivantes
   *  enchainent sur la derniere periode persistee. */
  readonly startPeriod?: number | undefined
  /** T82 -- archive (chemin absolu, empreinte deja verifiee) de la base du
   *  bras : l'espace d'une trajectoire SANS session persistee en est restaure
   *  au debut de sa premiere periode, avant les documents du moteur. Jamais
   *  restauree pour une trajectoire qui a deja une session persistee. */
  readonly baseArchive?: string | undefined
  /** T83 (ADR-024 decision 2) -- paquet de fond (chemin absolu) : a chaque
   *  periode F-PLATFORM, `docs/modules/<id>.md` est reecrit depuis le paquet et
   *  `docs/spec.md` y renvoie. Absent : documents de F-PLATFORM inchanges. */
  readonly backgroundBundle?: string | undefined
  /** T91 (ADR-027 decision 4) -- bras `test_hook: true` : le hook de tests est
   *  installe pour la session (II.1 de acceptance/T91.spec.ts). Absent ou
   *  `false` : aucun hook. */
  readonly testHook?: boolean | undefined
  /** T94 (ADR-027 decision 1) -- trajectoire F-PLATFORM conduite en
   *  F-PLATFORM-NET (`net: true`) : documents NET de la periode, puis `.env`
   *  et hook par `prepareCandidateServiceSession` (T93), et prompt NET.
   *  Absent : F-PLATFORM inchange. */
  readonly platformNet?: PlatformNetSession | undefined
}

/** T94 -- ce qu'une session F-PLATFORM-NET recoit du moteur. */
export interface PlatformNetSession {
  /** Service provisionne de la trajectoire (T93). */
  readonly service: TrajectoryService
}

/** T94 (II.2.b) -- avant chaque session NET (livraison et correction) : les
 *  documents de la periode, puis `.env` et le hook du bras (T93). */
function preparePlatformNetSession(workspaceDir: string, periodIndex: number, net: PlatformNetSession, testHook: TestHookInstall | null): void {
  materializeFPlatformNetPeriodDocs(workspaceDir, periodIndex)
  prepareCandidateServiceSession({ workspaceDir, service: net.service, testHook })
}

export interface ClaudeCliCandidate {
  readonly provider: 'claude-cli'
  readonly session_id: string
  readonly raw_output: string
  readonly commit_sha: string
  readonly workspace_dir: string
  readonly usage: readonly ClaudeCliPeriodUsage[]
}

export interface RunPeriodClaudeCliOutcome {
  readonly schema: 'bench.t49.claude_cli_period_result/1'
  readonly campaign_id: string
  readonly period_index: number | null
  readonly persisted: boolean
  readonly failure_reason: string | null
  readonly candidate?: ClaudeCliCandidate
}

export interface RereadClaudeCliPeriodInput {
  readonly campaignId: string
  readonly postgresDatabase: string
  readonly periodIndex: number
}

/** Motif de refus NOMME (A6, ADR-008 L98) — distinct des quatre motifs de
 *  T47.A4, jamais confondu avec un echec DE session (aucune session n'a ici
 *  jamais ete invoquee). */
export const REASON_LIVE_FLAG_ABSENT =
  "refus : --live absent, le fournisseur claude-cli n'est jamais invoque (ADR-008:L98)"

/** Motif NOMME quand `--test-reread-period <n>` vise une periode qui n'a
 *  jamais ete persistee pour cette trajectoire (jamais confondu avec un
 *  echec de session : aucune session n'est invoquee par une relecture). */
export const REASON_NO_PERIOD_PERSISTED = 'aucune periode persistee a cet indice pour cette trajectoire'

/** Motif NOMME (T73) : la trajectoire F-PLATFORM a deja ses 24 periodes ;
 *  aucune session n'est invoquee au-dela (ADR-021 decision 2). */
export const REASON_F_PLATFORM_EXHAUSTED = `refus : F-PLATFORM compte ${String(F_PLATFORM_PERIOD_COUNT)} periodes, aucune session au-dela (ADR-021)`

/* ══════════════════════════════ PostgreSQL réel (psql) ═══════════════════ */

function socketDir(): string {
  const h = process.env['PGHOST']
  if (h !== undefined && h.startsWith('/') && fs.existsSync(h)) return h
  return '/var/run/postgresql'
}

function pgUser(): string {
  return process.env['PGUSER'] ?? os.userInfo().username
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
      `run-period-claude-cli.psql(${db}) a échoué : ${(err.stdout ?? '') + (err.stderr ?? '') + (err.message ?? '')}`.slice(
        0,
        800,
      ),
    )
  }
}

const sqlLit = (s: string): string => `'${s.replace(/'/g, "''")}'`

const TABLE = 'bench_claude_cli_periods'

function ensureTable(db: string): void {
  runPsql(
    db,
    `CREATE TABLE IF NOT EXISTS ${TABLE} (
       campaign_id text NOT NULL,
       period_index integer NOT NULL,
       session_id text NOT NULL,
       raw_output text NOT NULL,
       commit_sha text NOT NULL,
       workspace_dir text NOT NULL,
       scenario_id text NOT NULL,
       usage jsonb NOT NULL,
       effort text,
       created_at timestamptz NOT NULL DEFAULT now(),
       PRIMARY KEY (campaign_id, period_index)
     )`,
  )
  // T60 (ADR-017:L32) -- colonne AJOUTEE a une table deja existante (base
  // reutilisee d'une tache anterieure a T60) : idempotent, jamais une
  // migration destructive.
  runPsql(db, `ALTER TABLE ${TABLE} ADD COLUMN IF NOT EXISTS effort text`)
}

function lastCompletedPeriod(db: string, campaignId: string): number {
  const out = runPsql(db, `SELECT COALESCE(MAX(period_index), 0) FROM ${TABLE} WHERE campaign_id = ${sqlLit(campaignId)}`)
  const n = Number.parseInt(out, 10)
  return Number.isInteger(n) ? n : 0
}

interface PersistedClaudeCliPeriod {
  readonly period_index: number
  readonly session_id: string
  readonly raw_output: string
  readonly commit_sha: string
  readonly workspace_dir: string
  readonly usage: readonly ClaudeCliPeriodUsage[]
}

/** T54.A1 (ADR-011:L49-53/L111-117) — relit une ligne persistee SANS JAMAIS
 *  decouper le texte brut de `psql` sur `\n`/`|` : `raw_output` (une sortie
 *  `claude -p` reelle) peut legitimement contenir les deux octets, et cette
 *  decoupe-la est PRECISEMENT le defaut que le premier essai reel a revele.
 *  `row_to_json` rend CHAQUE ligne comme UN SEUL champ JSON, dont le texte
 *  n'a plus aucun octet de controle non echappe (JSON echappe `\n` en deux
 *  caracteres `\`+`n`) : le decoupage externe sur `\n` (entre LIGNES) et le
 *  parsing JSON (a l'INTERIEUR d'une ligne) ne se melangent donc jamais,
 *  quel que soit le contenu de `raw_output`. */
interface PersistedClaudeCliPeriodRow {
  readonly period_index: unknown
  readonly session_id: unknown
  readonly raw_output: unknown
  readonly commit_sha: unknown
  readonly workspace_dir: unknown
  readonly usage: unknown
}

function rowToPersisted(row: PersistedClaudeCliPeriodRow): PersistedClaudeCliPeriod {
  return {
    period_index: typeof row.period_index === 'number' ? row.period_index : 0,
    session_id: typeof row.session_id === 'string' ? row.session_id : '',
    raw_output: typeof row.raw_output === 'string' ? row.raw_output : '',
    commit_sha: typeof row.commit_sha === 'string' ? row.commit_sha : '',
    workspace_dir: typeof row.workspace_dir === 'string' ? row.workspace_dir : '',
    usage: Array.isArray(row.usage) ? (row.usage as ClaudeCliPeriodUsage[]) : [],
  }
}

function readClaudeCliPeriod(db: string, campaignId: string, periodIndex: number): PersistedClaudeCliPeriod | null {
  const out = runPsql(
    db,
    `SELECT row_to_json(t) FROM (
       SELECT period_index, session_id, raw_output, commit_sha, workspace_dir, usage FROM ${TABLE}
         WHERE campaign_id = ${sqlLit(campaignId)} AND period_index = ${String(periodIndex)}
     ) t`,
  )
  if (out === '') return null
  let parsed: unknown
  try {
    parsed = JSON.parse(out)
  } catch {
    return null
  }
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) return null
  return rowToPersisted(parsed as PersistedClaudeCliPeriodRow)
}

function writeClaudeCliPeriod(
  db: string,
  campaignId: string,
  periodIndex: number,
  row: Omit<PersistedClaudeCliPeriod, 'period_index'> & {
    readonly scenarioId: string
    /** T60 (ADR-017:L32) -- `null` quand le manifeste ne porte pas
     *  `model.effort` : une colonne PRESENTE et NULLE, jamais une ligne
     *  absente ni une valeur de remplacement. */
    readonly effort: string | null
  },
): void {
  runPsql(
    db,
    `INSERT INTO ${TABLE}(campaign_id, period_index, session_id, raw_output, commit_sha, workspace_dir, scenario_id, usage, effort)
       VALUES (
         ${sqlLit(campaignId)}, ${String(periodIndex)}, ${sqlLit(row.session_id)}, ${sqlLit(row.raw_output)},
         ${sqlLit(row.commit_sha)}, ${sqlLit(row.workspace_dir)}, ${sqlLit(row.scenarioId)},
         ${sqlLit(JSON.stringify(row.usage))}::jsonb,
         ${row.effort === null ? 'NULL' : sqlLit(row.effort)}
       )
     ON CONFLICT (campaign_id, period_index) DO NOTHING`,
  )
}

/** Toutes les periodes persistees pour un ensemble de trajectoires (T46,
 *  agregat cumulatif A4) — jamais un compteur tenu en memoire par le
 *  processus qui vient d'ecrire (voir l'en-tete). */
/** Meme discipline que `readClaudeCliPeriod` ci-dessus (T54.A1) : UNE ligne
 *  JSON `row_to_json` PAR ENREGISTREMENT -- le decoupage externe sur `\n`
 *  (entre enregistrements) ne rencontre donc jamais un octet de controle
 *  non echappe issu de `raw_output`, puisque chaque ligne est elle-meme un
 *  texte JSON complet et auto-delimite. */
function readAllClaudeCliPeriods(db: string, campaignIds: readonly string[]): PersistedClaudeCliPeriod[] {
  if (campaignIds.length === 0) return []
  const liste = campaignIds.map(sqlLit).join(', ')
  const out = runPsql(
    db,
    `SELECT row_to_json(t) FROM (
       SELECT period_index, session_id, raw_output, commit_sha, workspace_dir, usage FROM ${TABLE}
         WHERE campaign_id IN (${liste}) ORDER BY campaign_id, period_index
     ) t`,
  )
  if (out === '') return []
  const results: PersistedClaudeCliPeriod[] = []
  for (const line of out.split('\n')) {
    if (line === '') continue
    let parsed: unknown
    try {
      parsed = JSON.parse(line)
    } catch {
      continue
    }
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) continue
    results.push(rowToPersisted(parsed as PersistedClaudeCliPeriodRow))
  }
  return results
}

/** Exportee pour `./pilot-conduct.ts` (T46/T49) : appelle elle-meme
 *  `ensureTable`, idempotent, pour rester correcte quel que soit l'ordre
 *  d'appel (meme discipline defensive que `readPersistedTrajectories` dans
 *  `./pilot-conduct.ts`, qui ne suppose jamais que sa table existe deja). */
function countClaudeCliPeriods(db: string, campaignId: string): number {
  ensureTable(db)
  const out = runPsql(db, `SELECT COUNT(*) FROM ${TABLE} WHERE campaign_id = ${sqlLit(campaignId)}`)
  const n = Number.parseInt(out, 10)
  return Number.isInteger(n) ? n : 0
}

/* ═══════════════════════ espace de travail git réel (T48, derivation) ════ */

/** Derivation STABLE du sous-repertoire d'une trajectoire sous
 *  `--candidate-workspace-root` (meme discipline que `./candidate-period.ts`,
 *  T48, III.1 : l'appelant ne nomme JAMAIS le sous-repertoire). */
function workspaceSubdir(campaignId: string): string {
  return createHash('sha256').update(campaignId, 'utf8').digest('hex').slice(0, 24)
}

function ensureWorkspace(root: string, campaignId: string): string {
  const dir = path.join(root, workspaceSubdir(campaignId))
  fs.mkdirSync(dir, { recursive: true })
  if (!fs.existsSync(path.join(dir, '.git'))) {
    execFileSync('git', ['init', '--quiet'], { cwd: dir, stdio: ['ignore', 'ignore', 'pipe'] })
  }
  return dir
}

/** T78 (ADR-022 decision 1) -- repertoire, sous `--candidate-workspace-root`,
 *  qui regroupe les configurations Claude des trajectoires : un FRERE des
 *  espaces de travail, jamais dans l'un d'eux (la configuration serait sinon
 *  commise avec le code du candidat et lue par le notateur). */
const CLAUDE_CONFIG_ROOT_DIRNAME = '.bench-claude-config'

/** T78 (ADR-022 decision 1) -- `CLAUDE_CONFIG_DIR` PROPRE a la trajectoire :
 *  derive du MEME hachage stable que son espace de travail, donc identique
 *  d'une periode a l'autre de la trajectoire et distinct entre deux
 *  trajectoires ; cree par le banc (vierge au depart), hors de l'espace de
 *  travail, et jamais celui de l'orchestrateur. Chemin ABSOLU. */
function ensureClaudeConfigDir(root: string, campaignId: string): string {
  const dir = path.resolve(root, CLAUDE_CONFIG_ROOT_DIRNAME, workspaceSubdir(campaignId))
  fs.mkdirSync(dir, { recursive: true })
  return dir
}

/** T91 (ADR-027 decision 4) -- installation du hook de tests d'une trajectoire
 *  (script hors de l'espace, sous le meme hachage stable), ou `null` pour un
 *  bras sans `test_hook`. */
function testHookOf(root: string, campaignId: string, enabled: boolean | undefined): TestHookInstall | null {
  return enabled === true ? testHookInstallFor(root, workspaceSubdir(campaignId)) : null
}

/** T89 (ADR-026 decision 6) -- racine, DANS le `.git` de l'espace de
 *  travail, des dossiers temporaires des sessions du candidat : sous l'espace
 *  (strictement), mais hors de l'arbre suivi -- git n'y regarde jamais, si bien
 *  que ni `git status` ni `git add -A` (du candidat ou du commit de fin) ne les
 *  voient, et le candidat ne voit aucune difference dans son depot. */
const SESSION_TMP_ROOT_SEGMENTS = ['.git', 'bench-tmp'] as const

/** Retire un dossier et tout son contenu, sans jamais lever : un reste
 *  (droits retires par le candidat, par exemple) est retente au balayage de
 *  la session suivante, et ne fait jamais echouer une periode. */
function removeQuietly(dir: string): void {
  try {
    fs.rmSync(dir, { recursive: true, force: true, maxRetries: 3 })
  } catch {
    /* retente au prochain balayage */
  }
}

/**
 * T89 (ADR-026 decision 6) -- execute UNE session `claude -p` du candidat
 * (livraison ou correction) avec son dossier temporaire PROPRE :
 *   1. balaie `<espace>/.git/bench-tmp/` : les restes d'une session sortie en
 *      erreur sans nettoyage ou dont le processus a ete tue (avec celui du
 *      banc, le `finally` ci-dessous n'a alors jamais couru) sont retires au
 *      plus tard ICI, avant la session suivante ;
 *   2. cree `<espace>/.git/bench-tmp/<uuid>` -- un nom neuf a chaque session,
 *      y compris une session rejouee, donc distinct et vide au demarrage ;
 *   3. le rend a `run` (qui le transmet a `launchClaudeCliPeriod`, donc a
 *      `TMPDIR`, `TMP` et `TEMP` de la session), puis le retire dans un
 *      `finally`, que la session ait abouti ou non.
 * Chemin ABSOLU (`os.tmpdir()` du candidat doit y mener depuis tout cwd).
 */
async function withSessionTmpDir<T>(workspaceDir: string, run: (sessionTmpDir: string) => Promise<T>): Promise<T> {
  const root = path.resolve(workspaceDir, ...SESSION_TMP_ROOT_SEGMENTS)
  removeQuietly(root)
  const dir = path.join(root, randomUUID())
  fs.mkdirSync(dir, { recursive: true })
  try {
    return await run(dir)
  } finally {
    removeQuietly(dir)
  }
}

/**
 * T90 (ADR-027 decision 3, acceptance/T90.spec.ts II) -- une session `claude -p`
 * du candidat, avec son grand livre des jetons :
 *   1. ouvre un collecteur OTLP HTTP/JSON propre a la session (127.0.0.1, port
 *      ephemere) et ecrit son adresse, avec les trois autres variables de
 *      telemetrie, dans la cle `env` de `$CLAUDE_CONFIG_DIR/settings.json` --
 *      JAMAIS dans l'environnement du processus (T78, T89) ;
 *   2. lance la session en `--output-format stream-json --verbose`, rien
 *      d'autre ne changeant dans l'argv ;
 *   3. ferme le collecteur une fois le processus termine et ses derniers envois
 *      recus, puis construit et persiste le grand livre. Un echec nomme (II.5)
 *      fait echouer la session en citant son code ; ses donnees brutes restent
 *      dans `bench_token_ledger_sessions`.
 * Une sortie qui n'est pas un flux `stream-json` (aucune ligne `system/init`)
 * ne donne aucun grand livre : rien n'y est ecrit, la session est classee comme
 * avant T90.
 */
async function launchCandidateSessionWithLedger(
  db: string,
  campaignId: string,
  claudeConfigDir: string,
  options: Omit<LaunchClaudeCliPeriodOptions, 'outputFormat' | 'claudeConfigDir'>,
  testHook: TestHookInstall | null,
): Promise<ClaudeCliPeriodResult> {
  const collector = await openOtlpCollector()
  let session: ClaudeCliPeriodResult
  let otel: Awaited<ReturnType<typeof collector.close>>
  try {
    // T91 : memoire de la CLI coupee et videe, hook (bras test_hook) retabli.
    prepareCandidateSessionConfig({ workspaceDir: options.workspaceDir, claudeConfigDir, testHook })
    writeTelemetrySettings(claudeConfigDir, collector.endpoint)
    session = await launchClaudeCliPeriod({ ...options, claudeConfigDir, outputFormat: 'stream-json' })
  } finally {
    otel = await collector.close()
  }
  // T91 (II.6) : les appels interceptes par le hook pendant la session.
  if (testHook !== null) persistTestHookCalls(db, campaignId, testHook)
  if (!session.ok || !isStreamJsonOutput(session.raw)) return session
  const ledger = buildTokenLedger(session.raw, otel.logs)
  persistTokenLedger(db, { campaignId, ledger, rawStream: session.raw, otel })
  if (ledger.status !== TOKEN_LEDGER_STATUS_RECONCILED) {
    return { ok: false, reason: tokenLedgerFailureReason(ledger), raw: session.raw }
  }
  return session
}

/** Commit de FIN de periode (ADR-008 L86-87) : TOUT ce que la session a
 *  ecrit dans l'espace de travail, commis APRES que la session a resolu —
 *  jamais avant (A1 : `git show <commit_sha>` doit porter l'ecriture de
 *  CETTE session). */
function commitWorkspace(dir: string, periodIndex: number, message?: string): string {
  execFileSync('git', ['add', '-A'], { cwd: dir, stdio: ['ignore', 'ignore', 'pipe'] })
  execFileSync(
    'git',
    [
      '-c',
      'user.email=bench-candidate@bench.test',
      '-c',
      'user.name=bench-candidate',
      'commit',
      '--quiet',
      '--allow-empty',
      '-m',
      message ?? `claude-cli period ${String(periodIndex)}`,
    ],
    { cwd: dir, stdio: ['ignore', 'ignore', 'pipe'] },
  )
  return execFileSync('git', ['rev-parse', 'HEAD'], { cwd: dir, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim()
}

/* ══════════════════════════════════ prompt (A2) ═══════════════════════════
 * Serialisation canonique (cles triees RECURSIVEMENT, ordre des tableaux
 * conserve) : MEME convention que `acceptance/T49.spec.ts` (fonction
 * `canonique`) et que `./candidate-period.ts` (`canonicalValue`) — c'est ce
 * qui rend la comparaison de sous-chaine de A2 robuste a l'ordre
 * d'enumeration des cles, jamais a leur contenu. */
function canonicalValue(v: unknown): unknown {
  if (Array.isArray(v)) return v.map(canonicalValue)
  if (v !== null && typeof v === 'object') {
    const obj = v as Record<string, unknown>
    const out: Record<string, unknown> = {}
    for (const k of Object.keys(obj).sort()) out[k] = canonicalValue(obj[k])
    return out
  }
  return v
}

/** Marqueur de PRESENCE du contrat d'application (T48), jamais une
 *  invocation du protocole NDJSON lui-meme (voir l'en-tete, section V de
 *  acceptance/T49.spec.ts). AUCUNE autre donnee (audit, controles,
 *  exigences d'une autre periode) n'entre ici — le danger de fuite (IV.(2))
 *  est evite PAR CONSTRUCTION. */
const CANDIDATE_PROTOCOL_MARKER = 'bench.candidate/1'

/** T50 (ADR-009 L44-51, L86 ; spec_source L84-90) : contrat `bench.candidate/2`,
 *  aligne sur `ScriptedApplication` (packages/scenario), AJOUTE au marqueur
 *  v1 ci-dessus sans le remplacer (ADR-009 L62-64 : « v1 reste en place [...]
 *  v2 s'y ajoute »). T52 (ADR-010 L38-44, L62) : cette description -- contrat
 *  METIER et mecanique de TRANSPORT (commande de lancement, signal de
 *  demarrage, forme des requetes/reponses) -- est desormais EXPORTEE une
 *  seule fois par `./candidate-protocol-v2.ts`, dont ce fichier et
 *  `./candidate-control-period.ts` derivent TOUS DEUX -- jamais une copie
 *  locale divergente. */

/** SC-004 (option A, arbitree le 2026-10-16) ; ADR-011 L107 : le candidat
 *  recoit les exigences revelees PRIVEES de tout champ de VERDICT -- le
 *  jugement porte sur une execution, jamais la regle. `satisfied` est le seul
 *  que porte la forme publiee (`PublishedRequirement`, @bench/scenario) ;
 *  `verdict` et `status` (vocabulaire des resultats de controle) sont retires
 *  par parallelisme -- MEME ensemble que `acceptance/T49.spec.ts`
 *  (`CHAMPS_VERDICT`). Le reste de chaque exigence est conserve tel quel. */
const VERDICT_FIELDS: readonly string[] = ['satisfied', 'verdict', 'status']

function withoutVerdict(requirements: readonly unknown[]): unknown[] {
  return requirements.map((r) => {
    if (r === null || typeof r !== 'object' || Array.isArray(r)) return r
    const out: Record<string, unknown> = {}
    for (const [k, v] of Object.entries(r as Record<string, unknown>)) {
      if (!VERDICT_FIELDS.includes(k)) out[k] = v
    }
    return out
  })
}

/** L'enonce en langue naturelle de T53 (`buildCandidatePeriodPrompt`,
 *  ADR-012 « Non corrige » #1) pour `periodIndex` — jamais recalcule
 *  localement : LA MEME description exportee que `./candidate-requirements-
 *  statement.ts` fixe pour `P1`..`P4`. `periodIndex` est borne a
 *  [1, longueur de CANDIDATE_REQUIREMENTS_PERIOD_KEYS] (meme discipline de
 *  clamp que `clockForPeriod`/`scriptedPeriodFor`, ailleurs dans ce
 *  paquet) : une periode hors de ce scenario de demonstration (P1-P4)
 *  n'omet jamais l'enonce, elle retombe sur celui de la derniere periode
 *  connue plutot que de faire echouer la session.
 */
function candidatePeriodStatement(periodIndex: number): string {
  const max = CANDIDATE_REQUIREMENTS_PERIOD_KEYS.length
  const clamped = Math.min(Math.max(periodIndex, 1), max)
  return buildCandidatePeriodPrompt(clamped)
}

function buildPrompt(requirements: readonly unknown[], periodIndex: number): string {
  const reqJson = JSON.stringify(canonicalValue(withoutVerdict(requirements)))
  return [
    `Protocole d'application ${CANDIDATE_PROTOCOL_MARKER} (voir bench candidate-period) : developpe le code candidat de cette periode comme un processus qui echangera, plus tard, des operations {op,args} en JSON ligne a ligne sur son entree et sa sortie standard.`,
    describeCandidateProtocolV2(),
    describeCandidateProtocolExamplesV2(periodIndex),
    `Verificateur de forme : ce depot contient deja, a sa racine, ${CANDIDATE_PROTOCOL_FORM_VERIFICATION_SCRIPT_FILENAME} — un script public qui rejoue ces memes exemples contre ton candidat (node ${CANDIDATE_PROTOCOL_FORM_VERIFICATION_SCRIPT_FILENAME}) et signale tout ecart de FORME avec le contrat. Il ignore les regles metier de cette periode (il ne connait aucune valeur attendue par un controle) : lance-le avant de conclure pour detecter un desaccord de nommage.`,
    "Enonce des exigences pour cette periode (regles actives, vocabulaire et parametres du modele attendu) :",
    candidatePeriodStatement(periodIndex),
    'Exigences revelees pour cette periode (JSON) :',
    reqJson,
  ].join('\n\n')
}

/** ADR-013 (T56) : écrit (ou réécrit) le vérificateur public de forme dans
 *  l'espace de travail de CHAQUE période, AVANT de lancer la session — pour
 *  que le candidat puisse le lancer lui-même pendant qu'il développe, et que
 *  `git show <commit_sha>` de la période le porte déjà quelle que soit la
 *  session. Contenu FIXE (dérivé du seul contrat `./candidate-protocol-v2.ts`,
 *  jamais du prompt ni d'une session) : écrire ce fichier n'est jamais une
 *  écriture du candidat lui-même (ADR-008 L86-87 : seul ce que LA SESSION a
 *  écrit est commis "apres" — ce fichier existe déjà AVANT qu'elle démarre). */
function writeProtocolFormVerificationScript(workspaceDir: string): void {
  fs.writeFileSync(path.join(workspaceDir, CANDIDATE_PROTOCOL_FORM_VERIFICATION_SCRIPT_FILENAME), buildCandidateProtocolFormVerificationScriptV2())
}

/* ══════════════════════════════════════════════════ l'orchestrateur (A1/A3/A6) */

/**
 * Avance la trajectoire `campaignId` d'EXACTEMENT une periode candidate
 * REELLE (T49). Refuse AVANT TOUT APPEL si `live` n'est pas vrai (A6) ;
 * sinon lance une session `claude -p` neuve (`@bench/agents`, T47) dans
 * l'espace de travail derive de `candidateWorkspaceRoot` (T48), et persiste
 * SEULEMENT SI la session a reussi (A3).
 */
export async function runPeriodOnceClaudeCli(input: RunPeriodClaudeCliInput): Promise<RunPeriodClaudeCliOutcome> {
  const campaignId = input.campaignId

  // ── A6 : refus AVANT tout appel, avant meme toute connexion PostgreSQL. ──
  if (!input.live) {
    return {
      schema: 'bench.t49.claude_cli_period_result/1',
      campaign_id: campaignId,
      period_index: null,
      persisted: false,
      failure_reason: REASON_LIVE_FLAG_ABSENT,
    }
  }

  const db = input.postgresDatabase
  ensureTable(db)
  const lastPeriod = lastCompletedPeriod(db, campaignId)
  const firstSession = lastPeriod === 0
  const periodIndex = firstSession ? Math.max(1, input.startPeriod ?? 1) : lastPeriod + 1
  const scenarioId = input.scenarioId ?? SCENARIO_DEFAULT

  // T66 (ADR-018 L216, ADR-019 decision 1) : une trajectoire F-LONG recoit le
  // contrat `bench.candidate/4` et l'enonce de SA periode (T62/T67), jamais
  // les exigences du scenario de demonstration ni le verificateur de forme
  // de `bench.candidate/2`, qui ne connait pas ce contrat.
  const fLong = scenarioId === F_LONG_SCENARIO_ID
  // T73 (ADR-021 decision 4) : une trajectoire F-PLATFORM recoit un prompt
  // court qui renvoie a docs/spec.md, docs/api.md et docs/tickets/Pnn.md, que
  // le moteur reecrit dans l'espace du candidat AVANT la session ; rien
  // d'autre du depot n'est touche.
  const fPlatform = scenarioId === F_PLATFORM_SCENARIO_ID
  if (fPlatform && periodIndex > F_PLATFORM_PERIOD_COUNT) {
    return {
      schema: 'bench.t49.claude_cli_period_result/1',
      campaign_id: campaignId,
      period_index: periodIndex,
      persisted: false,
      failure_reason: `${REASON_F_PLATFORM_EXHAUSTED} (P${String(periodIndex)})`,
    }
  }
  const net = fPlatform ? input.platformNet : undefined
  const prompt = fPlatform
    ? fPlatformDeliveryPrompt(periodIndex, input.methodInstruction, net !== undefined)
    : withMethodInstruction(
        fLong ? buildFLongPilotPrompt(periodIndex) : buildPrompt(await revealedRequirementsForPeriod(scenarioId, periodIndex), periodIndex),
        input.methodInstruction,
      )
  const workspaceDir = ensureWorkspace(input.candidateWorkspaceRoot, campaignId)
  // T82 : premiere session d'une trajectoire partie d'une base -- l'espace
  // est restaure depuis l'archive (et commis), PUIS le moteur ecrit ses
  // documents de la periode comme d'habitude.
  if (firstSession && input.baseArchive !== undefined) restoreWorkspaceFromBase(workspaceDir, input.baseArchive)
  const testHook = testHookOf(input.candidateWorkspaceRoot, campaignId, input.testHook)
  if (net !== undefined) {
    // T94 (II.2.b) : docs NET de la periode, `.env` et hook du bras.
    preparePlatformNetSession(workspaceDir, periodIndex, net, testHook)
  } else if (fPlatform) {
    materializeFPlatformPeriodDocs(workspaceDir, periodIndex)
    // T83 (ADR-024 decision 2) : docs/modules/ reecrit et renvoi de docs/spec.md.
    if (input.backgroundBundle !== undefined) materializeBackgroundDocs(workspaceDir, input.backgroundBundle)
  } else if (!fLong) writeProtocolFormVerificationScript(workspaceDir)
  const claudeConfigDir = ensureClaudeConfigDir(input.candidateWorkspaceRoot, campaignId)

  // T78 : `process.env` n'est que la SOURCE des variables admises par la
  // liste blanche de `@bench/agents` ; CLAUDE_CONFIG_DIR est celui de la
  // trajectoire, jamais celui de l'appelant.
  // T89 : TMPDIR, TMP et TEMP de la session sur un dossier qui lui est
  // propre, sous l'espace et hors de l'arbre suivi, vide apres la session.
  // T90 : flux stream-json, telemetrie par settings.json, grand livre.
  const session = await withSessionTmpDir(workspaceDir, (sessionTmpDir) =>
    launchCandidateSessionWithLedger(db, campaignId, claudeConfigDir, {
      workspaceDir,
      model: input.model,
      prompt,
      effort: input.effort,
      env: process.env,
      sessionTmpDir,
    }, testHook),
  )

  if (!session.ok) {
    return {
      schema: 'bench.t49.claude_cli_period_result/1',
      campaign_id: campaignId,
      period_index: periodIndex,
      persisted: false,
      failure_reason: session.reason,
    }
  }

  // ── CHECKPOINTING : commis APRES la reussite de la session (voir l'en-tete). ──
  const commitSha = commitWorkspace(workspaceDir, periodIndex)
  writeClaudeCliPeriod(db, campaignId, periodIndex, {
    session_id: session.sessionId,
    raw_output: session.raw,
    commit_sha: commitSha,
    workspace_dir: workspaceDir,
    scenarioId,
    usage: session.usage,
    effort: input.effort ?? null,
  })

  return {
    schema: 'bench.t49.claude_cli_period_result/1',
    campaign_id: campaignId,
    period_index: periodIndex,
    persisted: true,
    failure_reason: null,
    candidate: {
      provider: 'claude-cli',
      session_id: session.sessionId,
      raw_output: session.raw,
      commit_sha: commitSha,
      workspace_dir: workspaceDir,
      usage: session.usage,
    },
  }
}

/**
 * T86 (ADR-025 decision 2) -- le prompt de LIVRAISON d'une periode F-PLATFORM
 * pour un bras : le prompt commun de la periode (T73) suivi de la consigne de
 * methode du bras (T76). UNE seule fonction pour la livraison et pour les
 * sessions de correction de la porte de QA, qui le reprennent octet pour octet.
 */
export function fPlatformDeliveryPrompt(periodIndex: number, methodInstruction: string | null | undefined, net = false): string {
  // T94 : une trajectoire F-PLATFORM-NET recoit le prompt NET de la periode.
  return withMethodInstruction(net ? buildFPlatformNetPilotPrompt(periodIndex) : buildFPlatformPilotPrompt(periodIndex), methodInstruction)
}

export interface FPlatformCorrectionSessionInput {
  /** Identite de la trajectoire (celle de la livraison : meme espace, meme CLAUDE_CONFIG_DIR). */
  readonly campaignId: string
  readonly candidateWorkspaceRoot: string
  readonly model: string
  readonly effort?: string | undefined
  readonly prompt: string
  /** Message du commit de fin de session. */
  readonly commitMessage: string
  /** T90 -- base du banc : la session de correction, comme la livraison, est
   *  lancee en stream-json avec sa telemetrie, et son grand livre y est
   *  persiste. Absente : session lancee comme avant T90. */
  readonly postgresDatabase?: string | undefined
  /** T91 -- bras `test_hook: true` : le hook est installe pour la correction aussi. */
  readonly testHook?: boolean | undefined
  /** T94 -- correction d'une periode F-PLATFORM-NET : documents NET, `.env`
   *  et hook retablis avant la session (II.2.b). */
  readonly platformNet?: (PlatformNetSession & { readonly periodIndex: number }) | undefined
}

export interface FPlatformCorrectionSessionOutcome {
  readonly ok: boolean
  readonly failure_reason: string | null
  readonly session_id: string
  readonly raw_output: string
  readonly commit_sha: string
  readonly workspace_dir: string
  readonly usage: readonly ClaudeCliPeriodUsage[]
}

/**
 * T86 (ADR-025 decision 2) -- une session de correction : une session
 * `claude -p` NEUVE (meme lanceur que la livraison, donc meme argv au prompt
 * pres : `--no-session-persistence`, aucune reprise), dans le MEME espace de
 * travail et avec le MEME `CLAUDE_CONFIG_DIR` que la trajectoire (T78), puis le
 * commit de fin de session. Rien n'est persiste ici : la porte de QA persiste
 * le tour (`./f-platform-qa-gate.ts`).
 */
export async function runFPlatformCorrectionSession(input: FPlatformCorrectionSessionInput): Promise<FPlatformCorrectionSessionOutcome> {
  const workspaceDir = ensureWorkspace(input.candidateWorkspaceRoot, input.campaignId)
  const claudeConfigDir = ensureClaudeConfigDir(input.candidateWorkspaceRoot, input.campaignId)
  // T89 : meme dossier temporaire propre a la session que la livraison.
  const db = input.postgresDatabase
  const testHook = testHookOf(input.candidateWorkspaceRoot, input.campaignId, input.testHook)
  if (input.platformNet !== undefined) preparePlatformNetSession(workspaceDir, input.platformNet.periodIndex, input.platformNet, testHook)
  const session = await withSessionTmpDir(workspaceDir, (sessionTmpDir) => {
    const options = { workspaceDir, model: input.model, prompt: input.prompt, effort: input.effort, env: process.env, sessionTmpDir }
    // T90 : meme lanceur que la livraison (stream-json, telemetrie, grand livre).
    if (db !== undefined) return launchCandidateSessionWithLedger(db, input.campaignId, claudeConfigDir, options, testHook)
    // T91 : sans base, memoire coupee et videe et hook retabli tout de meme.
    prepareCandidateSessionConfig({ workspaceDir, claudeConfigDir, testHook })
    return launchClaudeCliPeriod({ ...options, claudeConfigDir })
  })
  if (!session.ok) {
    return { ok: false, failure_reason: session.reason, session_id: '', raw_output: session.raw ?? '', commit_sha: '', workspace_dir: workspaceDir, usage: [] }
  }
  const commitSha = commitWorkspace(workspaceDir, 0, input.commitMessage)
  return {
    ok: true,
    failure_reason: null,
    session_id: session.sessionId,
    raw_output: session.raw,
    commit_sha: commitSha,
    workspace_dir: workspaceDir,
    usage: session.usage,
  }
}

/**
 * `--test-reread-period <n>` (point d'injection NOMME, T49, II.1) : relit,
 * depuis un processus NEUF, EXACTEMENT ce que `runPeriodOnceClaudeCli` a
 * persiste pour cette periode — jamais le self-report en memoire de l'appel
 * qui l'a ecrite (A1/A3/A4).
 */
export function rereadClaudeCliPeriod(input: RereadClaudeCliPeriodInput): RunPeriodClaudeCliOutcome {
  const db = input.postgresDatabase
  ensureTable(db)
  const row = readClaudeCliPeriod(db, input.campaignId, input.periodIndex)
  if (row === null) {
    return {
      schema: 'bench.t49.claude_cli_period_result/1',
      campaign_id: input.campaignId,
      period_index: input.periodIndex,
      persisted: false,
      failure_reason: REASON_NO_PERIOD_PERSISTED,
    }
  }
  return {
    schema: 'bench.t49.claude_cli_period_result/1',
    campaign_id: input.campaignId,
    period_index: row.period_index,
    persisted: true,
    failure_reason: null,
    candidate: {
      provider: 'claude-cli',
      session_id: row.session_id,
      raw_output: row.raw_output,
      commit_sha: row.commit_sha,
      workspace_dir: row.workspace_dir,
      usage: row.usage,
    },
  }
}

/* ══════════════════════ agrégat cumulatif par modèle (T46/A4) ═══════════ */

/** Les six categories (acceptance/T47.spec.ts, III.1 ; acceptance/T49.spec.ts,
 *  CATEGORIES_USAGE) — jamais une septieme. */
const USAGE_CATEGORIES = [
  'input_fresh',
  'cache_read',
  'output',
  'cache_write_5m',
  'cache_write_1h',
  'cache_write_unresolved',
] as const

function zeroVector(): Record<string, number> {
  return {
    input_fresh: 0,
    cache_read: 0,
    output: 0,
    cache_write_5m: 0,
    cache_write_1h: 0,
    cache_write_unresolved: 0,
  }
}

/**
 * Reconstruit `candidate_token_report.by_model`, CUMULATIF sur TOUTES les
 * periodes REELLEMENT persistees pour les trajectoires `campaignIds`, par
 * relecture DIRECTE de `bench_claude_cli_periods` (A4) — jamais un compteur
 * tenu en memoire par `bench pilot-conduct` au fil de ses appels.
 */
export function aggregateClaudeCliUsage(
  postgresDatabase: string,
  campaignIds: readonly string[],
): Readonly<Record<string, Record<string, number>>> {
  ensureTable(postgresDatabase)
  const periods = readAllClaudeCliPeriods(postgresDatabase, campaignIds)
  const byModel = new Map<string, Record<string, number>>()
  for (const period of periods) {
    for (const u of period.usage) {
      const vector = byModel.get(u.model) ?? zeroVector()
      for (const cat of USAGE_CATEGORIES) {
        vector[cat] = (vector[cat] ?? 0) + (typeof u[cat] === 'number' ? u[cat] : 0)
      }
      byModel.set(u.model, vector)
    }
  }
  return Object.fromEntries(byModel)
}

/** T79 (ADR-022 decision 2) -- sessions persistees d'UNE trajectoire, par
 *  ordre de periode, relues telles que la base les porte (commit, sortie
 *  brute, usage, espace) : la reprise de `./pilot-conduct.ts` note sur ces
 *  seules valeurs une session dont la notation n'a pas ete persistee. */
function readPersistedClaudeCliSessions(db: string, campaignId: string): PersistedClaudeCliPeriod[] {
  ensureTable(db)
  return readAllClaudeCliPeriods(db, [campaignId])
}

export { countClaudeCliPeriods, readPersistedClaudeCliSessions }
export type { PersistedClaudeCliPeriod }
