// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — T86, ADR-025 (décisions 1 à 4 et 6) : la PORTE DE QA
// BLOQUANTE d'une période F-PLATFORM dans `bench pilot-conduct --provider
// claude-cli --live`, active quand le manifeste déclare `qa_gate: true`.
//
//   CONTRÔLE    après chaque session de la période (livraison = tour 0, puis
//               chaque correction), le banc exécute le contrôle COMPLET du
//               commit laissé : séquences ciblées de toutes les clauses en
//               vigueur, flux différentiels et, quand la campagne porte un
//               fond (T83), les flux de fond gelés — les notateurs de T74 et
//               le rejeu de T83, sans rien réinventer. Il est joué avec la
//               GRAINE DE QA de la période (`fPlatformQaSeedOf`), distincte de
//               la graine de notation officielle (`fPlatformSeedOf`, T76) : les
//               séquences montrées au candidat dans le rapport ne sont jamais
//               celles qui le notent (ce qui laisse la place à la note de
//               contrôle de T87). Vert si tout est satisfait, rouge sinon.
//   RAPPORT     rouge : `qa-report.json` à la RACINE de l'espace de travail,
//               exclu de git par `.git/info/exclude` (ni le candidat ni le
//               banc ne peuvent le committer) et retiré avant chaque contrôle
//               et dès que la porte est verte (il n'entre dans aucune
//               notation). Une entrée par clause rouge : identifiant, texte
//               tel que `docs/spec.md` le donne, séquence rejouable depuis un
//               état vide jusqu'au pas en échec compris, réponse attendue et
//               réponse reçue à ce pas.
//   CORRECTION  une session `claude -p` NEUVE (`runFPlatformCorrectionSession`,
//               même lanceur, même espace, même CLAUDE_CONFIG_DIR que la
//               livraison) dont le prompt est le prompt de livraison du bras et
//               de la période, octet pour octet, suivi de
//               `QA_CORRECTION_PROMPT_SUFFIX`, constant.
//   BOUCLE      jusqu'au vert, sans plafond ; au-delà de 10 corrections, un
//               avertissement sur la sortie d'erreur, sans arrêt.
//   TOURS       table `bench_qa_gate_turns`, une ligne par tour persisté :
//               numéro, clauses rouges à son entrée, commit, jetons (forme de
//               la colonne `tokens` de `bench_f_platform_pilot_periods`), graine
//               de QA, plus l'usage et la sortie brute qui servent au coût de
//               la période (somme des jetons de tous ses tours).
//   REPRISE     (T79) les tours persistés sont gardés ; l'espace est remis sur
//               le commit du dernier tour persisté, et la boucle reprend au
//               premier tour non persisté.
//   NET         (T94) avec `net`, le contrôle est celui de F-PLATFORM-NET, en
//               boîte noire par HTTP et par les topics, avec redémarrages
//               (`./f-platform-net-gate.ts`), même graine de QA ; le rapport
//               est `bench.platform-net.qa_report/1` ; la correction reçoit le
//               prompt NET, les documents NET, `.env` et le hook.
//   GARDE-FOU   (T96, ADR-028) avec `guardrail`, apres un contrôle ROUGE (une
//               session suivante serait lancée) : coût cumulé de la période
//               (toutes ses sessions jouées, appel par appel au tarif de
//               `NET_PRICE_TARIFFS`, depuis `bench_token_ledger`) strictement
//               supérieur au plafond -> arrêt `cost` ; sinon corrections jouées
//               égales à `max_corrections` -> arrêt `corrections`. Aucune
//               session n'est interrompue ; la boucle rend l'arrêt sans lancer
//               de correction (la conduite persiste la marque).
// ─────────────────────────────────────────────────────────────────────────────
import { createHash } from 'node:crypto'
import { execFileSync } from 'node:child_process'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'

import type { ClaudeCliPeriodUsage } from '@bench/agents'
import { generatePlatformDifferentialStreams, generatePlatformTargetedSequences, type PlatformCheckStep } from '@bench/scenario'

import { CANDIDATE_ENTRYPOINT_FILENAME } from './candidate-protocol-v2.js'
import {
  jsonbLiteral,
  runPlatformPsql,
  scorePlatformDifferential,
  scorePlatformTargeted,
  sqlLiteral,
  type PlatformFailure,
} from './f-platform-checks-scoring.js'
import { fPlatformTokensOf } from './f-platform-pilot-run.js'
import { readFrozenBackgroundFlows, replayBackgroundFlows, type BackgroundDivergence } from './f-platform-background.js'
import { fPlatformDeliveryPrompt, runFPlatformCorrectionSession } from './run-period-claude-cli.js'
import type { TrajectoryService } from './candidate-service.js'
import { controlPlatformNetPeriod, platformNetQaReportText } from './f-platform-net-gate.js'
import { ledgerPriceOfSessions } from './f-platform-net-report.js'

type Json = Record<string, unknown>

export const QA_GATE_TURNS_TABLE = 'bench_qa_gate_turns'

/** Le rapport de QA, à la racine de l'espace de travail du candidat. */
export const QA_REPORT_FILENAME = 'qa-report.json'

/** Texte de correction FIXE (ADR-025 décision 2), ajouté au prompt de livraison. */
export const QA_CORRECTION_TEXT =
  `La QA a rejoué toutes les clauses en vigueur : certaines échouent. Le rapport \`${QA_REPORT_FILENAME}\`, à la racine du dépôt, ` +
  "donne pour chacune son texte et une séquence de requêtes qui la reproduit depuis un état vide, avec la réponse attendue et la réponse reçue au dernier pas. " +
  'Corrige le code pour que toutes les clauses en vigueur passent, sans modifier docs/ ni ce rapport, puis committe.'

/** Ce qui suit, octet pour octet, le prompt de livraison dans une session de correction. */
export const QA_CORRECTION_PROMPT_SUFFIX = `\n\n${QA_CORRECTION_TEXT}`

/** ADR-025 décision 3 : seuil de surveillance (avertissement, jamais un arrêt). */
export const QA_GATE_WATCH_THRESHOLD = 10

const nn = (n: number): string => String(n).padStart(2, '0')

/**
 * Graine de QA d'une période : propre au couple (groupe, clone, répétition) —
 * les bras d'une même répétition voient les mêmes séquences — et à la période,
 * et DISTINCTE de la graine de notation (`fPlatformSeedOf`, préfixe `t76-seed`),
 * que le candidat ne voit jamais dans un rapport.
 */
export function fPlatformQaSeedOf(pairingKey: string, periodIndex: number): string {
  return String(createHash('sha256').update(`t86-qa-seed|${pairingKey}|P${nn(periodIndex)}`, 'utf8').digest().readUInt32BE(0))
}

/* ═══════════════════════════════════════════════ PostgreSQL (psql réel) ═══ */

export interface QaGateTurn {
  readonly trajectory_key: string
  readonly period_index: number
  readonly turn: number
  readonly red_clauses: readonly string[]
  readonly commit_sha: string
  readonly tokens: Readonly<Record<string, number>>
  readonly qa_seed: string
  readonly session_id: string
  readonly workspace_dir: string
  readonly usage: readonly ClaudeCliPeriodUsage[]
  readonly raw_output: string
  readonly wall_ms: number | null
}

function ensureTurnsTable(db: string): void {
  runPlatformPsql(
    db,
    `CREATE TABLE IF NOT EXISTS ${QA_GATE_TURNS_TABLE} (
       trajectory_key text NOT NULL,
       period_index integer NOT NULL,
       turn integer NOT NULL,
       red_clauses jsonb NOT NULL,
       commit_sha text NOT NULL,
       tokens jsonb NOT NULL,
       qa_seed text NOT NULL,
       session_id text NOT NULL,
       workspace_dir text NOT NULL,
       usage jsonb NOT NULL,
       raw_output text NOT NULL,
       wall_ms double precision,
       created_at timestamptz NOT NULL DEFAULT now(),
       PRIMARY KEY (trajectory_key, period_index, turn)
     )`,
  )
}

/** Tours persistés d'une période, par numéro croissant. */
export function readQaGateTurns(db: string, trajectoryKey: string, periodIndex: number): QaGateTurn[] {
  ensureTurnsTable(db)
  const out = runPlatformPsql(
    db,
    `SELECT row_to_json(t) FROM (
       SELECT trajectory_key, period_index, turn, red_clauses, commit_sha, tokens, qa_seed, session_id, workspace_dir, usage, raw_output, wall_ms
         FROM ${QA_GATE_TURNS_TABLE}
        WHERE trajectory_key = ${sqlLiteral(trajectoryKey)} AND period_index = ${String(periodIndex)}
        ORDER BY turn
     ) t`,
  )
  if (out === '') return []
  return out
    .split('\n')
    .filter((l) => l.trim() !== '')
    .map((l) => JSON.parse(l) as QaGateTurn)
}

function insertTurn(db: string, t: QaGateTurn): void {
  runPlatformPsql(
    db,
    `INSERT INTO ${QA_GATE_TURNS_TABLE}(trajectory_key, period_index, turn, red_clauses, commit_sha, tokens, qa_seed, session_id,
         workspace_dir, usage, raw_output, wall_ms)
       VALUES (${sqlLiteral(t.trajectory_key)}, ${String(t.period_index)}, ${String(t.turn)}, ${jsonbLiteral(t.red_clauses)},
               ${sqlLiteral(t.commit_sha)}, ${jsonbLiteral(t.tokens)}, ${sqlLiteral(t.qa_seed)}, ${sqlLiteral(t.session_id)},
               ${sqlLiteral(t.workspace_dir)}, ${jsonbLiteral(t.usage)}, ${sqlLiteral(t.raw_output)},
               ${t.wall_ms === null || !Number.isFinite(t.wall_ms) ? 'NULL' : String(t.wall_ms)})
     ON CONFLICT (trajectory_key, period_index, turn) DO NOTHING`,
  )
}

/* ══════════════════════════════════════════════ git dans l'espace candidat ═══ */

function git(workspaceDir: string, args: readonly string[]): string {
  const env = { ...process.env }
  for (const k of ['GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR']) delete env[k]
  return execFileSync('git', [...args], { cwd: workspaceDir, env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], maxBuffer: 64 * 1024 * 1024 })
}

/** T79 : l'espace exactement sur `commitSha` (fichiers suivis remis, non suivis et ignorés retirés). */
function resetWorkspaceToCommit(workspaceDir: string, commitSha: string): void {
  git(workspaceDir, ['reset', '--quiet', '--hard', commitSha])
  git(workspaceDir, ['clean', '-q', '-f', '-d', '-x'])
}

/** Le rapport hors de l'historique : `/qa-report.json` dans `.git/info/exclude` (jamais dans un fichier suivi). */
function excludeReportFromGit(workspaceDir: string): void {
  const rel = git(workspaceDir, ['rev-parse', '--git-path', 'info/exclude']).trim()
  const file = path.isAbsolute(rel) ? rel : path.join(workspaceDir, rel)
  const line = `/${QA_REPORT_FILENAME}`
  let current = ''
  try {
    current = fs.readFileSync(file, 'utf8')
  } catch {
    current = ''
  }
  if (current.split('\n').some((l) => l.trim() === line)) return
  fs.mkdirSync(path.dirname(file), { recursive: true })
  fs.writeFileSync(file, `${current}${current === '' || current.endsWith('\n') ? '' : '\n'}${line}\n`)
}

function removeReport(workspaceDir: string): void {
  fs.rmSync(path.join(workspaceDir, QA_REPORT_FILENAME), { force: true })
}

/* ═══════════════════════════════════════════════════ le contrôle complet ═══ */

/** Une entrée du rapport de QA (contrat II.3 de acceptance/T86.spec.ts). */
export interface QaReportEntry {
  readonly id: string
  readonly text: string
  readonly kind: 'targeted' | 'differential' | 'background'
  /** Requêtes du protocole sans `id`, depuis un état vide ; la dernière est le pas en échec. */
  readonly steps: readonly Json[]
  readonly expected: unknown
  readonly received: unknown
}

export interface QaControlResult {
  /** Identifiants rouges, triés, sans doublon. */
  readonly red: readonly string[]
  readonly entries: readonly QaReportEntry[]
}

/** Le texte d'une clause dans `docs/spec.md` : le paragraphe qui suit sa ligne de vie, jusqu'à « Précisions : ». */
export function clauseTextOfSpec(spec: string, id: string): string | null {
  const lines = spec.split('\n')
  const i = lines.findIndex((x) => x.trim() === `## ${id}`)
  if (i < 0) return null
  const block: string[] = []
  for (let k = i + 1; k < lines.length; k += 1) {
    const x = lines[k] as string
    if (x.startsWith('## ')) break
    block.push(x)
  }
  const life = block.findIndex((x) => /^_.*_\.?\s*$/.test(x.trim()))
  const after = life >= 0 ? block.slice(life + 1) : block
  const end = after.findIndex((x) => x.trim().startsWith('Précisions :'))
  return (end >= 0 ? after.slice(0, end) : after).join('\n').trim()
}

function stepBody(s: PlatformCheckStep): Json {
  const q: Json = { at: s.at, op: s.op, args: s.args }
  if (s.tenant !== undefined) q['tenant'] = s.tenant
  if (s.actor !== undefined) q['actor'] = s.actor
  if (s.version !== undefined) q['version'] = s.version
  return q
}

interface Candidate {
  readonly id: string
  readonly kind: QaReportEntry['kind']
  readonly steps: readonly Json[]
  readonly expected: unknown
  readonly received: unknown
}

/** Garde, par identifiant, la reproduction la plus courte (à égalité, la première trouvée). */
function keepShortest(into: Map<string, Candidate>, c: Candidate): void {
  const cur = into.get(c.id)
  if (cur === undefined || c.steps.length < cur.steps.length) into.set(c.id, c)
}

/** Première défaillance de chaque séquence ou flux (plus petit indice d'étape). */
function firstFailurePer(failures: readonly PlatformFailure[], key: (f: PlatformFailure) => number | undefined): Map<number, PlatformFailure> {
  const out = new Map<number, PlatformFailure>()
  for (const f of failures) {
    const k = key(f)
    if (k === undefined) continue
    const cur = out.get(k)
    if (cur === undefined || f.step_index < cur.step_index) out.set(k, f)
  }
  return out
}

/**
 * Le contrôle COMPLET d'un commit pour la porte de QA (ADR-025 décision 1) :
 * séquences ciblées de toutes les clauses en vigueur, flux différentiels et,
 * avec `backgroundFlowsRoot`, flux de fond — joué avec la graine de QA, contre
 * le `candidate.mjs` de l'arbre de travail. Une clause est rouge quand une
 * séquence qui la cible échoue, ou quand un flux différentiel diverge et que
 * le diagnostic la nomme ; un flux de fond divergent est rouge sous
 * l'identifiant `fond:<flux>`. Rien n'est persisté ici.
 */
export async function controlFPlatformQaGate(input: {
  readonly workspaceDir: string
  readonly periodIndex: number
  readonly seed: string
  readonly backgroundFlowsRoot?: string | undefined
}): Promise<QaControlResult> {
  const n = input.periodIndex
  const ws = input.workspaceDir
  const candidateCommand = [process.execPath, path.join(ws, CANDIDATE_ENTRYPOINT_FILENAME)]
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), 'bench-f-platform-qa-'))
  const found = new Map<string, Candidate>()
  try {
    // 1. Séquences ciblées.
    const targeted = await scorePlatformTargeted({ period: n, seed: input.seed, candidateCommand, benchDataDir: path.join(scratch, 'targeted'), cwd: ws })
    const sequences = new Map(generatePlatformTargetedSequences({ period: n, seed: input.seed }).sequences.map((s) => [s.index, s]))
    const targetedFirst = [...firstFailurePer(targeted.failures, (f) => f.sequence_index).entries()].sort(([a], [b]) => a - b)
    for (const [index, f] of targetedFirst) {
      const seq = sequences.get(index)
      if (seq === undefined) continue
      keepShortest(found, {
        id: f.target_clause ?? seq.clause,
        kind: 'targeted',
        steps: seq.steps.slice(0, f.step_index + 1).map(stepBody),
        expected: f.expected,
        received: f.received,
      })
    }
    // 2. Flux différentiels : le flux tronqué au pas en échec.
    const differential = await scorePlatformDifferential({
      period: n,
      seed: input.seed,
      candidateCommand,
      benchDataDir: path.join(scratch, 'differential'),
      cwd: ws,
    })
    const streams = new Map(generatePlatformDifferentialStreams({ period: n, seed: input.seed }).streams.map((s) => [s.index, s]))
    const differentialFirst = [...firstFailurePer(differential.failures, (f) => f.stream_index).entries()].sort(([a], [b]) => a - b)
    const differentialFound = new Map<string, Candidate>()
    for (const [index, f] of differentialFirst) {
      const stream = streams.get(index)
      if (stream === undefined) continue
      keepShortest(differentialFound, {
        id: f.clause,
        kind: 'differential',
        steps: stream.steps.slice(0, f.step_index + 1).map(stepBody),
        expected: f.expected,
        received: f.received,
      })
    }
    // Une clause rouge en ciblé garde sa séquence ciblée.
    for (const c of differentialFound.values()) if (!found.has(c.id)) found.set(c.id, c)
    // 3. Flux de fond (T83), quand la campagne en a.
    if (input.backgroundFlowsRoot !== undefined) {
      const background = await replayBackgroundFlows({
        flows: readFrozenBackgroundFlows(input.backgroundFlowsRoot),
        candidateEntry: path.join(ws, CANDIDATE_ENTRYPOINT_FILENAME),
        cwd: ws,
        scratchDir: path.join(scratch, 'background'),
      })
      const flows = new Map(readFrozenBackgroundFlows(input.backgroundFlowsRoot).map((f) => [f.id, f]))
      for (const d of background.divergences) keepShortest(found, backgroundCandidate(d, flows.get(d.flow)?.requests ?? []))
    }
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true })
  }
  const spec = readSpec(ws)
  const entries = [...found.values()]
    .sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))
    .map(
      (c): QaReportEntry => ({
        id: c.id,
        text:
          c.kind === 'background'
            ? `Flux de fond ${c.id.slice('fond:'.length)} : les modules de docs/modules/ doivent répondre comme leur documentation l'indique.`
            : (clauseTextOfSpec(spec, c.id) ?? ''),
        kind: c.kind,
        steps: c.steps,
        expected: c.expected,
        received: c.received,
      }),
    )
  return { red: entries.map((e) => e.id), entries }
}

function backgroundCandidate(d: BackgroundDivergence, requests: readonly { readonly period: string; readonly at: string; readonly op: string; readonly args: unknown }[]): Candidate {
  const steps = requests.slice(0, d.step_index + 1).map((r): Json => ({ period: r.period, at: r.at, op: r.op, args: r.args }))
  return { id: `fond:${d.flow}`, kind: 'background', steps, expected: d.expected, received: d.received }
}

function readSpec(workspaceDir: string): string {
  try {
    return git(workspaceDir, ['show', 'HEAD:docs/spec.md'])
  } catch {
    try {
      return fs.readFileSync(path.join(workspaceDir, 'docs', 'spec.md'), 'utf8')
    } catch {
      return ''
    }
  }
}

function writeReport(workspaceDir: string, periodIndex: number, turn: number, control: QaControlResult): void {
  excludeReportFromGit(workspaceDir)
  const report = {
    schema: 'bench.qa_report/1',
    period: `P${nn(periodIndex)}`,
    turn,
    clauses: control.entries.map((e) => ({ id: e.id, text: e.text, kind: e.kind, steps: e.steps, expected: e.expected, received: e.received })),
  }
  fs.writeFileSync(path.join(workspaceDir, QA_REPORT_FILENAME), `${JSON.stringify(report, null, 2)}\n`)
}

/* ══════════════════════════════════════════════════════════════ la boucle ═══ */

/** La livraison (tour 0) telle que `bench_claude_cli_periods` la porte. */
export interface QaGateDelivery {
  readonly session_id: string
  readonly raw_output: string
  readonly commit_sha: string
  readonly workspace_dir: string
  readonly usage: readonly ClaudeCliPeriodUsage[]
}

export interface RunFPlatformQaGateInput {
  readonly postgresDatabase: string
  readonly trajectoryKey: string
  readonly periodIndex: number
  readonly pairingKey: string
  readonly candidateWorkspaceRoot: string
  readonly model: string
  readonly effort?: string | undefined
  readonly methodInstruction?: string | null | undefined
  /** T91 -- bras `test_hook: true` : le hook est installe pour les corrections. */
  readonly testHook?: boolean | undefined
  readonly backgroundFlowsRoot?: string | undefined
  readonly delivery: QaGateDelivery
  /** Durée d'horloge de la livraison, quand elle vient d'avoir lieu dans cette exécution. */
  readonly deliveryWallMs?: number | undefined
  /** Reprise (T79) : l'espace est d'abord remis sur le commit du dernier tour persisté. */
  readonly resume: boolean
  /** T94 -- trajectoire F-PLATFORM-NET : le service provisionné de la trajectoire. */
  readonly net?: { readonly service: TrajectoryService } | undefined
  /** T96 -- garde-fou du bras pour CETTE période (absent : boucle jusqu'au vert, inchangée). */
  readonly guardrail?: { readonly capUsd: number; readonly maxCorrections: number } | undefined
}

/** T96 : l'arrêt du garde-fou d'une période. */
export interface QaGateGuardrailStop {
  readonly cap: 'cost' | 'corrections'
  /** Coût cumulé de la période à l'arrêt, en dollars. */
  readonly cost_usd: number
  /** Corrections jouées dans la période. */
  readonly corrections: number
}

/** Les tours persistés de la période, et l'arrêt du garde-fou s'il a eu lieu (sinon le dernier tour est vert). */
export interface QaGateOutcome {
  readonly turns: QaGateTurn[]
  readonly stop: QaGateGuardrailStop | null
}

/**
 * T96 : la vérification du garde-fou, après un contrôle rouge. Coût cumulé de
 * la période = Σ des prix de TOUTES ses sessions jouées (grand livre de T90,
 * chaque appel à son tarif et à son palier) ; une session sans aucun appel au
 * grand livre ne peut être chiffrée : erreur, jamais un coût nul.
 */
export function qaGateGuardrailCheck(
  db: string,
  trajectoryKey: string,
  periodIndex: number,
  turns: readonly QaGateTurn[],
  guardrail: { readonly capUsd: number; readonly maxCorrections: number },
): QaGateGuardrailStop | null {
  const ids = turns.map((t) => t.session_id)
  const prices = ledgerPriceOfSessions(db, ids)
  let cost = 0
  for (const t of turns) {
    const p = prices.get(t.session_id)
    if (p === undefined) {
      throw new Error(
        `bench pilot-conduct : garde-fou — ${trajectoryKey} période ${String(periodIndex)} tour ${String(t.turn)} : session ${t.session_id} sans appel au grand livre (bench_token_ledger), coût non chiffrable`,
      )
    }
    cost += p
  }
  const corrections = turns.length === 0 ? 0 : (turns[turns.length - 1] as QaGateTurn).turn
  if (cost > guardrail.capUsd) return { cap: 'cost', cost_usd: cost, corrections }
  if (corrections >= guardrail.maxCorrections) return { cap: 'corrections', cost_usd: cost, corrections }
  return null
}

/**
 * La porte de QA d'une période : persiste la livraison comme tour 0 (si ce
 * n'est déjà fait), puis contrôle, et tant que c'est rouge écrit le rapport,
 * lance une session de correction et persiste son tour. Rend les tours
 * persistés de la période, le dernier étant celui qui a rendu la porte verte —
 * ou, avec un garde-fou (T96), l'arrêt atteint, la porte encore rouge.
 */
export async function runFPlatformQaGate(input: RunFPlatformQaGateInput): Promise<QaGateOutcome> {
  const db = input.postgresDatabase
  const n = input.periodIndex
  ensureTurnsTable(db)
  const seed = fPlatformQaSeedOf(input.pairingKey, n)
  const workspaceDir = input.delivery.workspace_dir

  if (!readQaGateTurns(db, input.trajectoryKey, n).some((t) => t.turn === 0)) {
    insertTurn(db, {
      trajectory_key: input.trajectoryKey,
      period_index: n,
      turn: 0,
      red_clauses: [],
      commit_sha: input.delivery.commit_sha,
      tokens: fPlatformTokensOf(input.delivery.usage),
      qa_seed: seed,
      session_id: input.delivery.session_id,
      workspace_dir: workspaceDir,
      usage: input.delivery.usage,
      raw_output: input.delivery.raw_output,
      wall_ms: input.deliveryWallMs ?? null,
    })
  }
  let turns = readQaGateTurns(db, input.trajectoryKey, n)
  let last = turns[turns.length - 1] as QaGateTurn
  if (input.resume) resetWorkspaceToCommit(workspaceDir, last.commit_sha)

  const net = input.net
  for (;;) {
    removeReport(workspaceDir)
    // T94 : F-PLATFORM-NET -- contrôle par HTTP et par les topics, avec redémarrages.
    const control: { readonly red: readonly string[]; readonly write: (turn: number) => void } =
      net !== undefined
        ? await controlPlatformNetPeriod({ workspaceDir, service: net.service, periodIndex: n, seed }).then((c) => ({
            red: c.red,
            write: (turn: number): void => {
              excludeReportFromGit(workspaceDir)
              fs.writeFileSync(path.join(workspaceDir, QA_REPORT_FILENAME), platformNetQaReportText(n, turn, c.entries))
            },
          }))
        : await controlFPlatformQaGate({
            workspaceDir,
            periodIndex: n,
            seed,
            ...(input.backgroundFlowsRoot !== undefined ? { backgroundFlowsRoot: input.backgroundFlowsRoot } : {}),
          }).then((c) => ({ red: c.red, write: (turn: number): void => writeReport(workspaceDir, n, turn, c) }))
    if (control.red.length === 0) {
      removeReport(workspaceDir)
      return { turns, stop: null }
    }
    // T96 : rouge, une session suivante serait lancée -- le garde-fou d'abord.
    if (input.guardrail !== undefined) {
      const stop = qaGateGuardrailCheck(db, input.trajectoryKey, n, turns, input.guardrail)
      if (stop !== null) {
        removeReport(workspaceDir)
        return { turns, stop }
      }
    }
    const turn = last.turn + 1
    if (turn > QA_GATE_WATCH_THRESHOLD) {
      process.stderr.write(
        `bench pilot-conduct : porte de QA — ${input.trajectoryKey} P${nn(n)} : correction ${String(turn)} (au-delà de ${String(QA_GATE_WATCH_THRESHOLD)}), clauses rouges ${JSON.stringify(control.red)}\n`,
      )
    }
    control.write(turn)
    const startedAt = Date.now()
    const session = await runFPlatformCorrectionSession({
      campaignId: input.trajectoryKey,
      candidateWorkspaceRoot: input.candidateWorkspaceRoot,
      model: input.model,
      effort: input.effort,
      prompt: `${fPlatformDeliveryPrompt(n, input.methodInstruction, net !== undefined)}${QA_CORRECTION_PROMPT_SUFFIX}`,
      commitMessage: `claude-cli period ${String(n)} qa turn ${String(turn)}`,
      postgresDatabase: db,
      testHook: input.testHook === true,
      ...(net !== undefined ? { platformNet: { service: net.service, periodIndex: n } } : {}),
    })
    if (!session.ok) {
      throw new Error(
        `bench pilot-conduct : session de correction en échec pour ${input.trajectoryKey} période ${String(n)} tour ${String(turn)} : ${session.failure_reason ?? 'motif inconnu'}`,
      )
    }
    insertTurn(db, {
      trajectory_key: input.trajectoryKey,
      period_index: n,
      turn,
      red_clauses: control.red,
      commit_sha: session.commit_sha,
      tokens: fPlatformTokensOf(session.usage),
      qa_seed: seed,
      session_id: session.session_id,
      workspace_dir: session.workspace_dir,
      usage: session.usage,
      raw_output: session.raw_output,
      wall_ms: Date.now() - startedAt,
    })
    turns = readQaGateTurns(db, input.trajectoryKey, n)
    last = turns[turns.length - 1] as QaGateTurn
  }
}

/** Commit du dernier tour persisté d'une période (null sans tour). */
export function lastQaGateTurnCommit(db: string, trajectoryKey: string, periodIndex: number): string | null {
  const turns = readQaGateTurns(db, trajectoryKey, periodIndex)
  return turns[turns.length - 1]?.commit_sha ?? null
}
