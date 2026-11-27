// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — T95, ADR-027 (decisions 3, 4 et 6) : le rapport de
// l'experience F-PLATFORM-NET a trois bras T (temoin), M (methode), H (methode
// + hook), `net_analysis`, produit APRES COUP par `bench net-analysis` depuis la
// seule campagne en base (aucune session, aucun service, aucun broker).
//
// LA CAMPAGNE : les trajectoires de `bench_pilot_conduct_trajectories` de la
// campagne (et RIEN d'une autre campagne de la meme base) ; bras et repetition
// d'une trajectoire : colonnes `arm` et `repetition` de ses lignes notees
// (`bench_f_platform_pilot_periods`) ; periodes : les `period_index` distincts
// de ces lignes ; tours : `bench_qa_gate_turns` (T86) ; ventilation, outils et
// hook : `bench_token_ledger_costs`, `bench_token_ledger_tools` (T90) et
// `bench_test_hook_calls` (T91) des sessions de TOUS les tours.
//
// LES MESURES d'une periode sont celles de T87 (`repetitionPeriod` : cout de
// livraison verte = somme des jetons de tous les tours, rouges a l'entree du
// tour 1 dont regressions, note de controle de la ligne notee) ; s'y ajoutent
// le hook (appels interceptes, commandes chainees perdues) et les sous-agents.
//
// LE PRE-ENREGISTREMENT (ADR-027 decision 6) : H1_r = ln(cout M_r / cout T_r),
// H2_r = ln(cout H_r / cout M_r), apparies par repetition ; t apparie
// bilateral, IC a 95 % par Student (`oneSampleT`, T87) ; Holm sur deux
// hypotheses (`holm`, T85).
//
// LA VENTILATION (ADR-027 decision 3) : par categorie, cout direct (sortie +
// cache ecrit) et cout de persistance (cache lu), plus l'entree non cachee ;
// onze categories toujours presentes ; somme = cout du perimetre.
//
// LE QUATRIEME BRAS O ET LE PRIX (extension pre-enregistree le 22/11/2026,
// docs/pilot/experience-f-platform-net-preenregistrement.md) : O = consigne de
// T, autre modele. Un bras de plus dans les lignes notees est un bras de plus
// du rapport (`arms`, `costs`, `by_arm`) ; H1, H2 et leur Holm n'en dependent
// pas. Prix d'une session : Σ de ses appels `bench_token_ledger` au tarif
// catalogue du modele DE L'APPEL (`NET_PRICE_TARIFFS`, $ par million ; la CLI
// n'ecrit qu'en cache d'une heure) ; un modele hors de la table est une
// ERREUR, jamais un prix nul. H3_r = ln(prix O_r / prix T_r), apparie, t
// bilateral, famille de Holm PROPRE (un seul test : p_holm = p) ;
// `H3_sensitivity` : le meme test sur les repetitions >= 3.
//
// T96 (ADR-028, bras Haiku) : un tarif peut porter un palier `long_context`
// { above_prompt_tokens, input, output, cache_write_1h, cache_read } ; il
// s'applique a un APPEL dont le prompt (input + cache_read + cache_creation de
// CET appel) depasse strictement `above_prompt_tokens`. Chaque appel est donc
// chiffre SEUL (jamais le tarif d'une somme d'appels). Le meme chiffrage sert
// au garde-fou de la conduite (`ledgerPriceOfSessions`). `completion` rend,
// par bras, le taux d'achevement et les marques d'arret du garde-fou
// (`bench_guardrail_stops`).
// ─────────────────────────────────────────────────────────────────────────────
import { openS3ArtifactStore, putArtifact, s3TestServiceConfig } from '@bench/storage'

import { runPlatformPsql, sqlLiteral } from './f-platform-checks-scoring.js'
import { repetitionOfTrajectory, type FPlatformPilotPeriodRecord } from './f-platform-pilot-run.js'
import type { QaGateTurn } from './f-platform-qa-gate.js'
import { oneSampleT, repetitionPeriod, type RepetitionPeriod } from './f-platform-qa-report.js'
import { holm, statOf } from './f-platform-xl-report.js'
import {
  TOKEN_LEDGER_BASH_AUTRE_TABLE,
  TOKEN_LEDGER_BASH_GENRES,
  TOKEN_LEDGER_CATEGORIES,
  TOKEN_LEDGER_TARGET_SCOPES,
  TOKEN_LEDGER_TABLE,
  TOKEN_LEDGER_TARGETS,
  TOKEN_LEDGER_TARGETS_TABLE,
} from './token-ledger.js'

type Json = Record<string, unknown>

/** Alpha global du pre-enregistrement. */
export const NET_ALPHA = 0.05
/** Schema de la sortie de `bench net-analysis`. */
export const NET_ANALYSIS_RESULT_SCHEMA = 'bench.net_analysis.result/1'
/** Bras de l'experience, dans l'ordre du rapport. */
export const NET_ARMS = ['T', 'M', 'H'] as const
/** Extension : le bras O (consigne de T, autre modele), compare a T par H3. */
export const NET_ARM_O = 'O'
/** H3_sensitivity : repetitions retenues (le pre-enregistrement rapporte aussi E3 sur les paires 3 a 10). */
export const NET_H3_SENSITIVITY_FROM_REPETITION = 3

/** Tarif catalogue d'un modele, en dollars par million de jetons (cache ecrit : cache d'une heure). */
export interface NetPriceRates {
  readonly input: number
  readonly output: number
  readonly cache_write_1h: number
  readonly cache_read: number
}

/** T96 : palier « long contexte » d'un tarif, applique a un appel dont le prompt depasse strictement le seuil. */
export interface NetPriceLongContext extends NetPriceRates {
  readonly above_prompt_tokens: number
}

export interface NetPriceTariff extends NetPriceRates {
  /** T96 : absent = un seul palier. */
  readonly long_context?: NetPriceLongContext
}

/** La table de tarifs du prix (seule source ; un modele absent est une erreur). */
export const NET_PRICE_TARIFFS: Readonly<Record<string, NetPriceTariff>> = Object.freeze({
  'claude-sonnet-5-5': Object.freeze({ input: 2, output: 10, cache_write_1h: 4, cache_read: 0.1 }),
  'claude-opus-5-5': Object.freeze({ input: 4, output: 20, cache_write_1h: 8, cache_read: 0.2 }),
  // T96 (ADR-028) : deux paliers selon le prompt de CHAQUE requete.
  'claude-haiku-5-5': Object.freeze({
    input: 0.1,
    output: 0.5,
    cache_write_1h: 0.2,
    cache_read: 0.01,
    long_context: Object.freeze({ above_prompt_tokens: 100_000, input: 0.5, output: 2.5, cache_write_1h: 1, cache_read: 0.05 }),
  }),
})

/** Comptes d'UN appel du grand livre (T96 : jamais une somme d'appels, le palier depend de chaque appel). */
export interface NetPricedCall {
  readonly model: string
  readonly input_tokens: number
  readonly output_tokens: number
  readonly cache_creation_tokens: number
  readonly cache_read_tokens: number
}

/** Tarif d'un modele ; un modele hors de la table jette (jamais un prix nul ni devine). */
export function netPriceTariffOf(model: string, where = ''): NetPriceTariff {
  const t = Object.prototype.hasOwnProperty.call(NET_PRICE_TARIFFS, model) ? NET_PRICE_TARIFFS[model] : undefined
  if (t === undefined) {
    throw new Error(
      `bench net-analysis : modele ${JSON.stringify(model)} absent de la table de tarifs (${Object.keys(NET_PRICE_TARIFFS).join(', ')})${where === '' ? '' : ` ; ${where}`} — aucun prix n'est devine`,
    )
  }
  return t
}

/** T96 : les prix applicables a UN appel — palier `long_context` si son prompt (entree + cache lu + cache ecrit) depasse strictement le seuil. */
export function netPriceRatesOfCall(c: NetPricedCall, where = ''): NetPriceRates {
  const t = netPriceTariffOf(c.model, where)
  const lc = t.long_context
  if (lc === undefined) return t
  const prompt = c.input_tokens + c.cache_read_tokens + c.cache_creation_tokens
  return prompt > lc.above_prompt_tokens ? lc : t
}

/** Prix en dollars d'appels : Σ (entree·in + sortie·out + cache ecrit·cw + cache lu·cr) / 1e6, chaque appel seul, au tarif (et au palier) de cet appel. */
export function netPriceUsd(calls: readonly NetPricedCall[], where = ''): number {
  let s = 0
  for (const c of calls) {
    const t = netPriceRatesOfCall(c, where)
    s += c.input_tokens * t.input + c.output_tokens * t.output + c.cache_creation_tokens * t.cache_write_1h + c.cache_read_tokens * t.cache_read
  }
  return s / 1e6
}

/** T96 : les appels du grand livre (T90) de sessions, un par ligne, par session. */
function ledgerCallsOfSessions(db: string, sessionsSql: string): Map<string, NetPricedCall[]> {
  const calls = new Map<string, NetPricedCall[]>()
  for (const r of rowsOf<{ session_id: string; model: string; i: number; o: number; w: number; r: number }>(
    db,
    `SELECT row_to_json(x) FROM (
       SELECT session_id, model, input_tokens AS i, output_tokens AS o, cache_creation_tokens AS w, cache_read_tokens AS r
         FROM ${TOKEN_LEDGER_TABLE} WHERE session_id IN (${sessionsSql})
        ORDER BY session_id, rank
     ) x`,
  )) {
    const l = calls.get(r.session_id) ?? []
    l.push({ model: r.model, input_tokens: Number(r.i), output_tokens: Number(r.o), cache_creation_tokens: Number(r.w), cache_read_tokens: Number(r.r) })
    calls.set(r.session_id, l)
  }
  return calls
}

/**
 * T96 (garde-fou) : prix en dollars de chaque session donnee, depuis ses appels
 * du grand livre, au tarif de `NET_PRICE_TARIFFS` (meme chiffrage que le
 * rapport). Une session sans aucun appel au grand livre est absente du
 * resultat ; un modele hors de la table jette.
 */
export function ledgerPriceOfSessions(db: string, sessionIds: readonly string[]): Map<string, number> {
  const out = new Map<string, number>()
  if (sessionIds.length === 0 || !existingTables(db, [TOKEN_LEDGER_TABLE]).has(TOKEN_LEDGER_TABLE)) return out
  const list = sessionIds.map((x) => sqlLiteral(x)).join(', ')
  for (const [sid, l] of ledgerCallsOfSessions(db, `SELECT unnest(ARRAY[${list}]::text[])`)) out.set(sid, netPriceUsd(l, `session ${sid}`))
  return out
}

export interface NetReportInput {
  readonly postgresDatabase: string
  readonly campaignId: string
}

/* ═══════════════════════════════════════════ lecture de la campagne ═══ */

function rowsOf<T>(db: string, sql: string): T[] {
  const out = runPlatformPsql(db, sql)
  if (out === '') return []
  return out
    .split('\n')
    .filter((l) => l.trim() !== '')
    .map((l) => JSON.parse(l) as T)
}

/** Tables presentes dans la base (une table absente se lit vide). */
function existingTables(db: string, names: readonly string[]): Set<string> {
  const list = names.map((n) => sqlLiteral(n)).join(', ')
  const out = runPlatformPsql(
    db,
    `SELECT c.relname FROM pg_class c JOIN pg_namespace s ON s.oid = c.relnamespace
      WHERE c.relname IN (${list}) AND s.nspname = ANY (current_schemas(false)) AND c.relkind IN ('r', 'p', 'v')`,
  )
  return new Set(out.split('\n').map((l) => l.trim()).filter((l) => l !== ''))
}

interface PeriodRow extends FPlatformPilotPeriodRecord {
  readonly trajectory_key: string
  readonly arm: string | null
  readonly repetition: number | null
}

interface SessionCost {
  input: number
  direct_output: number
  direct_cache_creation: number
  persistence: number
}

interface CampaignData {
  readonly rows: PeriodRow[]
  readonly turns: QaGateTurn[]
  /** session -> categorie -> cout */
  readonly costs: Map<string, Map<string, SessionCost>>
  /** T90 II.9 : session -> genre de Bash:autre -> cout */
  readonly genres: Map<string, Map<string, SessionCost>>
  /** T90 II.9 : session -> "portee|cible" -> cout */
  readonly targets: Map<string, Map<string, SessionCost>>
  /** session -> { explore, other } */
  readonly subagents: Map<string, { explore: number; other: number }>
  /** session -> { intercepted, chained_lost } */
  readonly hook: Map<string, { intercepted: number; chained_lost: number }>
  /** Extension (bras O) : session -> prix en dollars de ses appels du grand livre (absente : aucun appel). */
  readonly prices: Map<string, number>
  /** T96 : marques d'arret du garde-fou de la campagne. */
  readonly stops: GuardrailStopRow[]
  /** T96 : trajectoires de la campagne (`bench_pilot_conduct_trajectories`). */
  readonly trajectoryKeys: string[]
}

/** T96 : la table des marques d'arret du garde-fou (ecrite par la conduite). */
export const GUARDRAIL_STOPS_TABLE = 'bench_guardrail_stops'

/** T96 : une marque d'arret (une par trajectoire arretee). */
export interface GuardrailStopRow {
  readonly campaign_id: string
  readonly trajectory_key: string
  readonly arm: string
  readonly repetition: number
  readonly period_index: number
  readonly cap: 'cost' | 'corrections'
  readonly cost_usd: number
  readonly corrections: number
}

/** T96 : DDL de `bench_guardrail_stops` (idempotent). */
export const GUARDRAIL_STOPS_DDL = `CREATE TABLE IF NOT EXISTS ${GUARDRAIL_STOPS_TABLE} (
  campaign_id text NOT NULL,
  trajectory_key text NOT NULL,
  arm text NOT NULL,
  repetition integer NOT NULL,
  period_index integer NOT NULL,
  cap text NOT NULL CHECK (cap IN ('cost', 'corrections')),
  cost_usd double precision NOT NULL,
  corrections integer NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (campaign_id, trajectory_key)
)`

function readGuardrailStops(db: string, campaignId: string, present: boolean): GuardrailStopRow[] {
  if (!present) return []
  return rowsOf<GuardrailStopRow>(
    db,
    `SELECT row_to_json(x) FROM (
       SELECT campaign_id, trajectory_key, arm, repetition, period_index, cap, cost_usd, corrections
         FROM ${GUARDRAIL_STOPS_TABLE} WHERE campaign_id = ${sqlLiteral(campaignId)}
        ORDER BY repetition, trajectory_key
     ) x`,
  ).map((r) => ({ ...r, repetition: Number(r.repetition), period_index: Number(r.period_index), cost_usd: Number(r.cost_usd), corrections: Number(r.corrections) }))
}

function readCampaign(db: string, campaignId: string): CampaignData {
  const T_TRAJ = 'bench_pilot_conduct_trajectories'
  const T_ROWS = 'bench_f_platform_pilot_periods'
  const T_TURNS = 'bench_qa_gate_turns'
  const T_COSTS = 'bench_token_ledger_costs'
  const T_TOOLS = 'bench_token_ledger_tools'
  const T_HOOK = 'bench_test_hook_calls'
  const T_GENRES = TOKEN_LEDGER_BASH_AUTRE_TABLE
  const T_TARGETS = TOKEN_LEDGER_TARGETS_TABLE
  const T_LEDGER = TOKEN_LEDGER_TABLE
  const present = existingTables(db, [T_TRAJ, T_ROWS, T_TURNS, T_COSTS, T_TOOLS, T_HOOK, T_GENRES, T_TARGETS, T_LEDGER, GUARDRAIL_STOPS_TABLE])
  const empty: CampaignData = {
    rows: [],
    turns: [],
    costs: new Map(),
    genres: new Map(),
    targets: new Map(),
    subagents: new Map(),
    hook: new Map(),
    prices: new Map(),
    stops: [],
    trajectoryKeys: [],
  }
  if (!present.has(T_TRAJ) || !present.has(T_ROWS)) return empty

  // Les trajectoires de LA campagne, seule table qui les y rattache.
  const ofCampaign = `SELECT trajectory_key FROM ${T_TRAJ} WHERE campaign_id = ${sqlLiteral(campaignId)}`

  const rows = rowsOf<PeriodRow>(
    db,
    `SELECT row_to_json(x) FROM (
       SELECT p.trajectory_key, p.period_index, p.arm, p.repetition, p.seed, p.commit_sha, p.targeted, p.regressions, p.tokens, p.background
         FROM ${T_ROWS} p
        WHERE p.trajectory_key IN (${ofCampaign})
        ORDER BY p.trajectory_key, p.period_index
     ) x`,
  ).map((r) => ({ ...r, regressions: [...(r.regressions ?? [])], targeted: { ...(r.targeted ?? {}) }, background: r.background ?? null }))

  const stops = readGuardrailStops(db, campaignId, present.has(GUARDRAIL_STOPS_TABLE))
  const trajectoryKeys = runPlatformPsql(db, `${ofCampaign} ORDER BY trajectory_key`)
    .split('\n')
    .map((l) => l.trim())
    .filter((l) => l !== '')

  if (!present.has(T_TURNS)) return { ...empty, rows, stops, trajectoryKeys }
  const turns = rowsOf<QaGateTurn>(
    db,
    `SELECT row_to_json(x) FROM (
       SELECT trajectory_key, period_index, turn, red_clauses, commit_sha, tokens, qa_seed, session_id, workspace_dir, usage, raw_output, wall_ms
         FROM ${T_TURNS}
        WHERE trajectory_key IN (${ofCampaign})
        ORDER BY trajectory_key, period_index, turn
     ) x`,
  )
  // Les sessions de TOUS les tours de la campagne.
  const sessions = `SELECT session_id FROM ${T_TURNS} WHERE trajectory_key IN (${ofCampaign})`

  const costs = new Map<string, Map<string, SessionCost>>()
  if (present.has(T_COSTS)) {
    for (const r of rowsOf<{ session_id: string; category: string; i: number; o: number; w: number; r: number }>(
      db,
      `SELECT row_to_json(x) FROM (
         SELECT session_id, category, SUM(input_tokens)::bigint AS i, SUM(direct_output_tokens)::bigint AS o,
                SUM(direct_cache_creation_tokens)::bigint AS w, SUM(persistence_cache_read_tokens)::bigint AS r
           FROM ${T_COSTS} WHERE session_id IN (${sessions})
          GROUP BY session_id, category
       ) x`,
    )) {
      const m = costs.get(r.session_id) ?? new Map<string, SessionCost>()
      m.set(r.category, { input: Number(r.i), direct_output: Number(r.o), direct_cache_creation: Number(r.w), persistence: Number(r.r) })
      costs.set(r.session_id, m)
    }
  }

  /** T90 II.9 : lignes (session, cle) -> cout d'une table de repartition. */
  const quadsOf = (table: string, key: string): Map<string, Map<string, SessionCost>> => {
    const out = new Map<string, Map<string, SessionCost>>()
    if (!present.has(table)) return out
    for (const r of rowsOf<{ session_id: string; k: string; i: number; o: number; w: number; r: number }>(
      db,
      `SELECT row_to_json(x) FROM (
         SELECT session_id, ${key} AS k, SUM(input_tokens)::bigint AS i, SUM(direct_output_tokens)::bigint AS o,
                SUM(direct_cache_creation_tokens)::bigint AS w, SUM(persistence_cache_read_tokens)::bigint AS r
           FROM ${table} WHERE session_id IN (${sessions})
          GROUP BY session_id, k
       ) x`,
    )) {
      const m = out.get(r.session_id) ?? new Map<string, SessionCost>()
      m.set(r.k, { input: Number(r.i), direct_output: Number(r.o), direct_cache_creation: Number(r.w), persistence: Number(r.r) })
      out.set(r.session_id, m)
    }
    return out
  }
  const genres = quadsOf(T_GENRES, 'genre')
  const targets = quadsOf(T_TARGETS, `scope || '|' || target`)

  const subagents = new Map<string, { explore: number; other: number }>()
  if (present.has(T_TOOLS)) {
    for (const r of rowsOf<{ session_id: string; explore: number; other: number }>(
      db,
      `SELECT row_to_json(x) FROM (
         SELECT session_id,
                COUNT(*) FILTER (WHERE category = 'Task:Explore') AS explore,
                COUNT(*) FILTER (WHERE category = 'Task:autre') AS other
           FROM ${T_TOOLS} WHERE session_id IN (${sessions})
          GROUP BY session_id
       ) x`,
    )) {
      subagents.set(r.session_id, { explore: Number(r.explore), other: Number(r.other) })
    }
  }

  const hook = new Map<string, { intercepted: number; chained_lost: number }>()
  if (present.has(T_HOOK)) {
    for (const r of rowsOf<{ session_id: string; intercepted: number; chained_lost: number }>(
      db,
      `SELECT row_to_json(x) FROM (
         SELECT session_id, COUNT(*) AS intercepted,
                COALESCE(SUM(CASE WHEN jsonb_typeof(chained_lost) = 'array' THEN jsonb_array_length(chained_lost) ELSE 0 END), 0)::bigint AS chained_lost
           FROM ${T_HOOK} WHERE session_id IN (${sessions})
          GROUP BY session_id
       ) x`,
    )) {
      hook.set(r.session_id, { intercepted: Number(r.intercepted), chained_lost: Number(r.chained_lost) })
    }
  }

  // Extension (bras O) : prix de chaque session, au tarif du modele de chaque appel.
  // T96 : chaque appel seul (le palier depend du prompt de l'appel).
  const prices = new Map<string, number>()
  if (present.has(T_LEDGER)) {
    for (const [sid, l] of ledgerCallsOfSessions(db, sessions)) prices.set(sid, netPriceUsd(l, `session ${sid}`))
  }

  return { rows, turns, costs, genres, targets, subagents, hook, prices, stops, trajectoryKeys }
}

/* ═══════════════════════════════════════════ la ventilation ═══ */

type Breakdown = { total: number; categories: Record<string, Json> }

function emptyQuads(): Map<string, SessionCost> {
  return new Map(TOKEN_LEDGER_CATEGORIES.map((c) => [c, { input: 0, direct_output: 0, direct_cache_creation: 0, persistence: 0 }]))
}

function addSession(acc: Map<string, SessionCost>, costs: Map<string, SessionCost> | undefined): void {
  if (costs === undefined) return
  for (const [c, q] of costs) {
    const a = acc.get(c) ?? { input: 0, direct_output: 0, direct_cache_creation: 0, persistence: 0 }
    a.input += q.input
    a.direct_output += q.direct_output
    a.direct_cache_creation += q.direct_cache_creation
    a.persistence += q.persistence
    acc.set(c, a)
  }
}

function breakdownOf(acc: Map<string, SessionCost>): Breakdown {
  const totalOf = (q: SessionCost): number => q.input + q.direct_output + q.direct_cache_creation + q.persistence
  let total = 0
  for (const q of acc.values()) total += totalOf(q)
  // Les onze categories d'abord, dans l'ordre de T90 ; une categorie inconnue suit.
  const names = [...TOKEN_LEDGER_CATEGORIES, ...[...acc.keys()].filter((c) => !(TOKEN_LEDGER_CATEGORIES as readonly string[]).includes(c)).sort()]
  const categories: Record<string, Json> = {}
  for (const c of names) {
    const q = acc.get(c) ?? { input: 0, direct_output: 0, direct_cache_creation: 0, persistence: 0 }
    const t = totalOf(q)
    categories[c] = {
      input: q.input,
      direct_output: q.direct_output,
      direct_cache_creation: q.direct_cache_creation,
      direct: q.direct_output + q.direct_cache_creation,
      persistence: q.persistence,
      total: t,
      share: total > 0 ? t / total : 0,
    }
  }
  return { total, categories }
}

/** Composantes d'un cout, part rapportee a `of`. */
function componentsOf(q: SessionCost | undefined, of: number): Json {
  const x = q ?? { input: 0, direct_output: 0, direct_cache_creation: 0, persistence: 0 }
  const t = x.input + x.direct_output + x.direct_cache_creation + x.persistence
  return {
    input: x.input,
    direct_output: x.direct_output,
    direct_cache_creation: x.direct_cache_creation,
    direct: x.direct_output + x.direct_cache_creation,
    persistence: x.persistence,
    total: t,
    share: of > 0 ? t / of : 0,
  }
}
const totalOfCost = (q: SessionCost | undefined): number =>
  q === undefined ? 0 : q.input + q.direct_output + q.direct_cache_creation + q.persistence

/** T90 II.9 : Bash:autre par genre ; total = celui de la categorie Bash:autre du perimetre. */
function bashAutreBreakdownOf(costs: Map<string, SessionCost>, genres: Map<string, SessionCost>): Json {
  const total = totalOfCost(costs.get('Bash:autre'))
  const out: Record<string, Json> = {}
  for (const g of TOKEN_LEDGER_BASH_GENRES) out[g] = componentsOf(genres.get(g), total)
  return { total, genres: out }
}

/** T90 II.9 : par portee et par cible ; total d'une portee = sa categorie, ou son genre de Bash:autre. */
function targetBreakdownOf(costs: Map<string, SessionCost>, genres: Map<string, SessionCost>, targets: Map<string, SessionCost>): Json {
  const scopes: Record<string, Json> = {}
  for (const sc of TOKEN_LEDGER_TARGET_SCOPES) {
    const total = totalOfCost(sc === 'lecture' || sc === 'ecriture' ? genres.get(sc) : costs.get(sc))
    const out: Record<string, Json> = {}
    for (const t of TOKEN_LEDGER_TARGETS) out[t] = componentsOf(targets.get(`${sc}|${t}`), total)
    scopes[sc] = { total, targets: out }
  }
  return { scopes }
}

function testShareOf(b: Breakdown): { tokens: number; total: number; share: number } {
  const e = b.categories['Bash:tests']
  const tokens = typeof e?.['total'] === 'number' ? e['total'] : 0
  return { tokens, total: b.total, share: b.total > 0 ? tokens / b.total : 0 }
}

/* ═══════════════════════════════════════════ le rapport ═══ */

interface NetPeriod extends RepetitionPeriod {
  readonly sessions: readonly string[]
}

interface ArmData {
  readonly byRepetition: Map<number, { trajectory_key: string; periods: Map<number, NetPeriod> }>
}

const sum = (xs: readonly number[]): number => xs.reduce((a, b) => a + b, 0)
const costOf = (e: RepetitionPeriod): number => sum(e.turnTokens)

export function fPlatformNetReport(input: NetReportInput): Json {
  const data = readCampaign(input.postgresDatabase, input.campaignId)
  const periods = [...new Set(data.rows.map((r) => r.period_index))].sort((a, b) => a - b)

  const turnsOf = new Map<string, QaGateTurn[]>()
  for (const t of data.turns) {
    const k = `${t.trajectory_key}\u0000${String(t.period_index)}`
    const l = turnsOf.get(k) ?? []
    l.push(t)
    turnsOf.set(k, l)
  }

  /* ── bras -> repetition -> periode ── */
  const arms = new Map<string, ArmData>()
  for (const row of data.rows) {
    const arm = row.arm
    if (arm === null || arm === '') continue
    const r = row.repetition ?? repetitionOfTrajectory(row.trajectory_key)
    if (r === null) continue
    const d = arms.get(arm) ?? { byRepetition: new Map() }
    arms.set(arm, d)
    const e = d.byRepetition.get(r) ?? { trajectory_key: row.trajectory_key, periods: new Map<number, NetPeriod>() }
    d.byRepetition.set(r, e)
    const turns = [...(turnsOf.get(`${row.trajectory_key}\u0000${String(row.period_index)}`) ?? [])].sort((a, b) => a.turn - b.turn)
    e.periods.set(row.period_index, { ...repetitionPeriod(r, row, turns), sessions: turns.map((t) => t.session_id) })
  }
  const armNames = [...NET_ARMS, ...[...arms.keys()].filter((a) => !(NET_ARMS as readonly string[]).includes(a)).sort()]
  const repsOf = (d: ArmData | undefined): number[] => (d === undefined ? [] : [...d.byRepetition.keys()].sort((a, b) => a - b))

  /** Cout d'une trajectoire : somme sur les periodes de la campagne ; null si une periode manque. */
  const trajectoryCost = (d: ArmData | undefined, r: number): number | null => {
    const e = d?.byRepetition.get(r)
    if (e === undefined || periods.length === 0) return null
    let s = 0
    for (const n of periods) {
      const p = e.periods.get(n)
      if (p === undefined) return null
      s += costOf(p)
    }
    return s
  }

  /** Extension (bras O) : prix d'une periode = Σ des prix de ses sessions ; null si une session n'a aucun appel. */
  const periodPrice = (e: NetPeriod): number | null => {
    let s = 0
    for (const sid of e.sessions) {
      const p = data.prices.get(sid)
      if (p === undefined) return null
      s += p
    }
    return s
  }
  /** Prix d'une trajectoire : Σ sur les periodes de la campagne ; null si une periode manque ou n'a pas de prix. */
  const trajectoryPrice = (d: ArmData | undefined, r: number): number | null => {
    const e = d?.byRepetition.get(r)
    if (e === undefined || periods.length === 0) return null
    let s = 0
    for (const n of periods) {
      const p = e.periods.get(n)
      const v = p === undefined ? null : periodPrice(p)
      if (v === null) return null
      s += v
    }
    return s
  }

  const hookOf = (e: NetPeriod): { intercepted: number; chained_lost: number } => {
    let intercepted = 0
    let chained = 0
    for (const s of e.sessions) {
      const h = data.hook.get(s)
      if (h === undefined) continue
      intercepted += h.intercepted
      chained += h.chained_lost
    }
    return { intercepted, chained_lost: chained }
  }
  const subagentsOf = (e: NetPeriod): { explore: number; other: number } => {
    let explore = 0
    let other = 0
    for (const s of e.sessions) {
      const x = data.subagents.get(s)
      if (x === undefined) continue
      explore += x.explore
      other += x.other
    }
    return { explore, other }
  }
  const controlSatisfied = (e: RepetitionPeriod): number => Object.values(e.row.targeted).filter((v) => v.score === 1).length
  const correctionShare = (e: RepetitionPeriod): number => (costOf(e) > 0 ? sum(e.turnTokens.slice(1)) / costOf(e) : 0)

  /* ── par bras ── */
  const costsOut: Json = {}
  const pricesOut: Json = {}
  const byArm: Json = {}
  const armBreakdowns = new Map<string, Breakdown>()
  const periodBreakdowns = new Map<string, Map<number, Breakdown>>()
  for (const a of armNames) {
    const d = arms.get(a)
    const reps = repsOf(d)
    costsOut[a] = reps.map((r) => ({ repetition: r, trajectory_key: d?.byRepetition.get(r)?.trajectory_key, tokens: trajectoryCost(d, r) }))
    pricesOut[a] = reps.map((r) => ({ repetition: r, trajectory_key: d?.byRepetition.get(r)?.trajectory_key, usd: trajectoryPrice(d, r) }))
    const armAcc = emptyQuads()
    const armGenres = new Map<string, SessionCost>()
    const armTargets = new Map<string, SessionCost>()
    const perPeriod = new Map<number, Breakdown>()
    const periodsOut: Json[] = []
    for (const n of periods) {
      const entries = reps.map((r) => d?.byRepetition.get(r)?.periods.get(n)).filter((e): e is NetPeriod => e !== undefined)
      const acc = emptyQuads()
      const genresAcc = new Map<string, SessionCost>()
      const targetsAcc = new Map<string, SessionCost>()
      for (const e of entries) {
        for (const s of e.sessions) {
          addSession(acc, data.costs.get(s))
          addSession(armAcc, data.costs.get(s))
          addSession(genresAcc, data.genres.get(s))
          addSession(armGenres, data.genres.get(s))
          addSession(targetsAcc, data.targets.get(s))
          addSession(armTargets, data.targets.get(s))
        }
      }
      const breakdown = breakdownOf(acc)
      perPeriod.set(n, breakdown)
      periodsOut.push({
        period: n,
        period_key: `P${String(n).padStart(2, '0')}`,
        cost: statOf(entries.map(costOf)),
        delivery_cost: statOf(entries.map((e) => e.turnTokens[0] ?? 0)),
        correction_share: statOf(entries.map(correctionShare)),
        turns: statOf(entries.map((e) => e.turnTokens.length)),
        red_at_turn0: statOf(entries.map((e) => e.red.length)),
        regressions_at_turn0: statOf(entries.map((e) => e.regressions.length)),
        control_satisfied: statOf(entries.map(controlSatisfied)),
        control_regressions: statOf(entries.map((e) => e.row.regressions.length)),
        hook_intercepted: statOf(entries.map((e) => hookOf(e).intercepted)),
        hook_chained_lost: statOf(entries.map((e) => hookOf(e).chained_lost)),
        subagent_explore: statOf(entries.map((e) => subagentsOf(e).explore)),
        subagent_other: statOf(entries.map((e) => subagentsOf(e).other)),
        breakdown,
        bash_autre_breakdown: bashAutreBreakdownOf(acc, genresAcc),
        target_breakdown: targetBreakdownOf(acc, genresAcc, targetsAcc),
        repetitions: entries.map((e) => ({
          repetition: e.repetition,
          trajectory_key: d?.byRepetition.get(e.repetition)?.trajectory_key,
          tokens: costOf(e),
          delivery_tokens: e.turnTokens[0] ?? 0,
          correction_tokens: sum(e.turnTokens.slice(1)),
          correction_share: correctionShare(e),
          turns: e.turnTokens.length,
          red_at_turn0: [...e.red],
          regressions_at_turn0: [...e.regressions],
          control: {
            seed: e.row.seed,
            commit_sha: e.row.commit_sha,
            satisfied: controlSatisfied(e),
            total: Object.keys(e.row.targeted).length,
            regressions: [...e.row.regressions],
          },
          hook: hookOf(e),
          subagents: subagentsOf(e),
        })),
      })
    }
    const breakdown = breakdownOf(armAcc)
    armBreakdowns.set(a, breakdown)
    periodBreakdowns.set(a, perPeriod)
    byArm[a] = {
      trajectories: reps.map((r) => ({ repetition: r, trajectory_key: d?.byRepetition.get(r)?.trajectory_key })),
      total_cost: sum(reps.map((r) => sum(periods.map((n) => {
        const p = d?.byRepetition.get(r)?.periods.get(n)
        return p === undefined ? 0 : costOf(p)
      })))),
      // Extension (bras O) : Σ des prix des periodes du bras ; null si une session n'a aucun appel.
      total_price_usd: ((): number | null => {
        let s = 0
        for (const r of reps) {
          for (const n of periods) {
            const p = d?.byRepetition.get(r)?.periods.get(n)
            if (p === undefined) continue
            const v = periodPrice(p)
            if (v === null) return null
            s += v
          }
        }
        return s
      })(),
      breakdown,
      bash_autre_breakdown: bashAutreBreakdownOf(armAcc, armGenres),
      target_breakdown: targetBreakdownOf(armAcc, armGenres, armTargets),
      periods: periodsOut,
    }
  }

  /* ── T96 : taux d'achevement et marques d'arret du garde-fou, par bras ── */
  const metaOf = new Map<string, { arm: string; repetition: number; periods: Set<number> }>()
  for (const row of data.rows) {
    if (row.arm === null || row.arm === '') continue
    const r = row.repetition ?? repetitionOfTrajectory(row.trajectory_key)
    if (r === null) continue
    const m = metaOf.get(row.trajectory_key) ?? { arm: row.arm, repetition: r, periods: new Set<number>() }
    m.periods.add(row.period_index)
    metaOf.set(row.trajectory_key, m)
  }
  const stopOf = new Map(data.stops.map((x) => [x.trajectory_key, x]))
  for (const x of data.stops) {
    if (!metaOf.has(x.trajectory_key)) metaOf.set(x.trajectory_key, { arm: x.arm, repetition: x.repetition, periods: new Set<number>() })
  }
  const completionArms = [...armNames, ...[...new Set(data.stops.map((x) => x.arm))].filter((a) => !armNames.includes(a)).sort()]
  const completionOut: Json = {}
  for (const a of completionArms) {
    const keys = data.trajectoryKeys.filter((k) => metaOf.get(k)?.arm === a)
    const stopped = keys.filter((k) => stopOf.has(k))
    const completed = keys.filter((k) => !stopOf.has(k) && periods.length > 0 && periods.every((n) => metaOf.get(k)?.periods.has(n) === true))
    completionOut[a] = {
      trajectories: keys.length,
      completed: completed.length,
      stopped: stopped.length,
      completion_rate: keys.length === 0 ? null : completed.length / keys.length,
      stops: stopped
        .map((k) => stopOf.get(k) as GuardrailStopRow)
        .sort((x, y) => x.repetition - y.repetition || (x.trajectory_key < y.trajectory_key ? -1 : x.trajectory_key > y.trajectory_key ? 1 : 0))
        .map((x) => ({ repetition: x.repetition, trajectory_key: x.trajectory_key, period: x.period_index, cap: x.cap, cost_usd: x.cost_usd, corrections: x.corrections })),
    }
  }

  /* ── H1 et H2, apparies par repetition ── */
  const logRatio = (
    num: string,
    den: string,
    measure: (d: ArmData | undefined, r: number) => number | null = trajectoryCost,
  ): { repetition: number; value: number }[] => {
    const dn = arms.get(num)
    const dd = arms.get(den)
    const out: { repetition: number; value: number }[] = []
    for (const r of repsOf(dd)) {
      const x = measure(dn, r)
      const y = measure(dd, r)
      if (x === null || y === null || !(x > 0) || !(y > 0)) continue
      out.push({ repetition: r, value: Math.log(x / y) })
    }
    return out
  }
  const h1 = oneSampleT(logRatio('M', 'T'))
  const h2 = oneSampleT(logRatio('H', 'M'))
  const pOf = (x: Json): number | null => (typeof x['p'] === 'number' ? x['p'] : null)
  const [p1, p2] = holm([pOf(h1), pOf(h2)])
  const decide = (p: number | null | undefined): boolean | null => (typeof p === 'number' ? p < NET_ALPHA : null)

  /* ── Extension : H3 = ln(prix O / prix T), apparie, famille de Holm propre ── */
  const h3Values = logRatio(NET_ARM_O, 'T', trajectoryPrice)
  const h3Of = (values: { repetition: number; value: number }[]): Json => {
    const h = oneSampleT(values)
    const [ph] = holm([pOf(h)])
    return { ...h, p_holm: ph ?? null, reject: decide(ph) }
  }
  const h3 = h3Of(h3Values)
  const h3Sensitivity = {
    from_repetition: NET_H3_SENSITIVITY_FROM_REPETITION,
    ...h3Of(h3Values.filter((v) => v.repetition >= NET_H3_SENSITIVITY_FROM_REPETITION)),
  }

  /* ── part de Bash:tests dans M contre celle du hook dans H ── */
  const shareOf = (b: Breakdown | undefined): { tokens: number; total: number; share: number } =>
    b === undefined ? { tokens: 0, total: 0, share: 0 } : testShareOf(b)
  const tsM = shareOf(armBreakdowns.get('M'))
  const tsH = shareOf(armBreakdowns.get('H'))

  return {
    alpha: NET_ALPHA,
    campaign_id: input.campaignId,
    arms: armNames,
    hypotheses: ['H1', 'H2'],
    correction: 'holm',
    cost_measure: 'tokens_total_all_turns',
    // Extension (bras O) : H3, famille de Holm propre, sur le prix.
    secondary_hypotheses: ['H3'],
    price_measure: 'usd_list_price_per_ledger_call',
    tariffs: NET_PRICE_TARIFFS,
    periods,
    categories: [...TOKEN_LEDGER_CATEGORIES],
    definitions: {
      cost: 'cout de livraison verte : somme des jetons (total) de tous les tours persistes de la periode (livraison et corrections) ; cout d une trajectoire : somme sur les periodes de la campagne ; cout total d un bras : somme de ses trajectoires',
      correction_share: 'jetons des tours >= 1 / cout de livraison verte',
      red_at_turn0: 'clauses rouges a l entree du tour 1 ([] sans tour 1) ; regressions : celles entrees en vigueur avant la periode',
      control: 'note de controle : ligne notee de la periode ; satisfied = clauses ciblees de score 1 ; total = clauses ciblees',
      hook: 'intercepted = appels de bench_test_hook_calls des sessions de la periode ; chained_lost = somme des longueurs de chained_lost',
      subagents: 'explore / other = appels de categorie Task:Explore / Task:autre des sessions de la periode',
      H1: 'ln(cout M / cout T) par repetition (apparie) ; t apparie bilateral, ddl n-1, IC a 95 % par Student',
      H2: 'ln(cout H / cout M) par repetition (apparie) ; t apparie bilateral, ddl n-1, IC a 95 % par Student',
      holm: 'Holm sur deux hypotheses (H1, H2) ; reject = p_holm < alpha',
      breakdown: 'par categorie : input (entree non cachee), direct = sortie + cache ecrit, persistence = cache lu ; total = input + direct + persistence',
      test_share: 'jetons de Bash:tests / cout total du perimetre, bras M (methode) contre bras H (hook)',
      bash_autre_breakdown: 'Bash:autre par genre (lecture, ecriture, git, autre ; T90 II.9) ; total = celui de Bash:autre dans breakdown ; share = total du genre / total',
      target_breakdown: 'par portee (Read, Grep, Glob, Edit, Write, genres lecture et ecriture de Bash:autre) et par cible (test, prod, docs, autre ; T90 II.9) ; total d une portee = sa categorie ou son genre ; share = total de la cible / total de la portee',
      tariffs: 'tarif catalogue en dollars par million de jetons : input (entree non cachee), output, cache_write_1h (cache ecrit, cache d une heure, le seul que la CLI ecrit), cache_read',
      price: 'prix d une session : Σ de ses appels bench_token_ledger de (input_tokens·input + output_tokens·output + cache_creation_tokens·cache_write_1h + cache_read_tokens·cache_read) / 1e6, au tarif du modele de l appel ; un modele hors de tariffs est une erreur ; prix d une trajectoire (prices.usd) : Σ des sessions de tous les tours, sur les periodes de la campagne (null si une periode manque ou si une session n a aucun appel) ; total_price_usd : Σ du bras',
      H3: 'ln(prix O / prix T) par repetition (apparie) ; t apparie bilateral, ddl n-1, IC a 95 % par Student ; famille de Holm propre (un test : p_holm = p), hors de celle de H1 et H2',
      H3_sensitivity: 'H3 sur les seules repetitions >= from_repetition',
      long_context: 'palier d un tarif (T96) : un appel dont le prompt (input_tokens + cache_read_tokens + cache_creation_tokens de cet appel) depasse strictement above_prompt_tokens est chiffre aux quatre prix de long_context, sinon aux prix de base ; chaque appel est chiffre seul',
      completion: 'par bras (T96) : trajectories = trajectoires de la campagne du bras (lignes notees ou marque d arret) ; stopped = celles qui ont une marque de bench_guardrail_stops ; completed = les autres qui ont une ligne notee pour chaque periode de la campagne ; completion_rate = completed / trajectories (null si 0) ; stops = marques du bras par repetition croissante',
    },
    completion: completionOut,
    costs: costsOut,
    prices: pricesOut,
    H1: { ...h1, p_holm: p1 ?? null, reject: decide(p1) },
    H2: { ...h2, p_holm: p2 ?? null, reject: decide(p2) },
    H3: h3,
    H3_sensitivity: h3Sensitivity,
    by_arm: byArm,
    test_share: {
      M: tsM,
      H: tsH,
      difference: tsH.share - tsM.share,
      periods: periods.map((n) => ({
        period: n,
        M: shareOf(periodBreakdowns.get('M')?.get(n)),
        H: shareOf(periodBreakdowns.get('H')?.get(n)),
      })),
    },
  }
}

/* ═══════════════════════════════════════════ le rapport texte ═══ */

const fmt = (v: unknown, digits = 6): string => (typeof v === 'number' && Number.isFinite(v) ? (Number.isInteger(v) ? String(v) : v.toFixed(digits)) : 'n/a')

/** Rapport en texte ; ses lignes fixes (II.1 de la suite T95) y sont telles quelles. */
export function netAnalysisText(na: Json): string {
  const lines: string[] = []
  lines.push(`Rapport net_analysis -- campagne ${String(na['campaign_id'] ?? '')}`)
  lines.push(`alpha ${fmt(na['alpha'], 2)} ; periodes ${JSON.stringify(na['periods'])}`)
  lines.push('')
  const hyp = (key: 'H1' | 'H2' | 'H3', label: string): void => {
    const h = (na[key] ?? {}) as Json
    lines.push(`${key} ${label} : ${h['reject'] === true ? 'rejetee' : 'non rejetee'}`)
    const ci = Array.isArray(h['ci95']) ? (h['ci95'] as unknown[]) : []
    lines.push(
      `  n ${fmt(h['n'])}, moyenne ${fmt(h['mean'])}, sd ${fmt(h['sd'])}, IC95 [${fmt(ci[0])} ; ${fmt(ci[1])}], t ${fmt(h['t'])}, ddl ${fmt(h['df'])}, p ${fmt(h['p'])}, p Holm ${fmt(h['p_holm'])}`,
    )
    if (typeof h['p'] !== 'number') lines.push('  (non calculable : moins de deux repetitions appariees ou ecart-type nul)')
  }
  hyp('H1', 'ln(M/T)')
  hyp('H2', 'ln(H/M)')
  lines.push('')
  // Extension (bras O) : H3 sur le prix, famille de Holm propre.
  const h3 = (na['H3'] ?? {}) as Json
  if (typeof h3['n'] === 'number' && h3['n'] > 0) {
    hyp('H3', 'ln(prix O/prix T)')
    const s = (na['H3_sensitivity'] ?? {}) as Json
    const ci = Array.isArray(s['ci95']) ? (s['ci95'] as unknown[]) : []
    lines.push(
      `  repetitions >= ${fmt(s['from_repetition'])} : n ${fmt(s['n'])}, moyenne ${fmt(s['mean'])}, IC95 [${fmt(ci[0])} ; ${fmt(ci[1])}], p ${fmt(s['p'])}`,
    )
    lines.push('  (famille de Holm propre : p Holm = p ; H1 et H2 restent ajustees entre elles)')
    lines.push('')
  }
  const byArm = (na['by_arm'] ?? {}) as Record<string, Json>
  const arms = Array.isArray(na['arms']) ? (na['arms'] as string[]) : Object.keys(byArm)
  for (const a of arms) {
    const e = byArm[a]
    if (e === undefined) continue
    lines.push(`bras ${a} : cout total ${fmt(e['total_cost'])}`)
  }
  for (const a of arms) {
    const e = byArm[a]
    if (e === undefined) continue
    lines.push(`bras ${a} : prix total ${fmt(e['total_price_usd'], 4)} $`)
  }
  lines.push('')
  for (const a of arms) {
    const e = byArm[a]
    if (e === undefined) continue
    lines.push(`== bras ${a}`)
    for (const p of (Array.isArray(e['periods']) ? e['periods'] : []) as Json[]) {
      const m = (k: string): string => fmt(((p[k] ?? {}) as Json)['mean'], 4)
      lines.push(
        `  ${String(p['period_key'])} : cout ${m('cost')}, corrections ${m('correction_share')}, tours ${m('turns')}, rouges ${m('red_at_turn0')} dont regressions ${m('regressions_at_turn0')}, controle ${m('control_satisfied')} (regressions ${m('control_regressions')}), hook ${m('hook_intercepted')} appels / ${m('hook_chained_lost')} chainees perdues, Explore ${m('subagent_explore')}, autres sous-agents ${m('subagent_other')}`,
      )
    }
    const b = (e['breakdown'] ?? {}) as Json
    const cats = (b['categories'] ?? {}) as Record<string, Json>
    lines.push(`  ventilation (total ${fmt(b['total'])}) :`)
    for (const [c, q] of Object.entries(cats)) {
      lines.push(`    ${c} : entree ${fmt(q['input'])}, direct ${fmt(q['direct'])}, persistance ${fmt(q['persistence'])}, total ${fmt(q['total'])} (${fmt(q['share'], 4)})`)
    }
  }
  const ts = (na['test_share'] ?? {}) as Json
  lines.push('')
  lines.push(`part de Bash:tests : M ${fmt((ts['M'] as Json | undefined)?.['share'])}, H ${fmt((ts['H'] as Json | undefined)?.['share'])}, difference H - M ${fmt(ts['difference'])}`)
  return `${lines.join('\n')}\n`
}

/* ═══════════════════════════════════════════ la commande ═══ */

export interface NetAnalysisInput extends NetReportInput {
  readonly s3Bucket: string
}

/** `bench net-analysis` : rapport depuis la base, artefacts JSON et texte dans le stockage objet reel. */
export async function runNetAnalysis(input: NetAnalysisInput): Promise<Json> {
  const netAnalysis = fPlatformNetReport(input)
  const cfg = await s3TestServiceConfig()
  const store = await openS3ArtifactStore({ ...cfg, prefix: `t95/${input.s3Bucket}/${input.campaignId}` })
  const json = await putArtifact(store, Buffer.from(JSON.stringify(netAnalysis), 'utf8'))
  const text = await putArtifact(store, Buffer.from(netAnalysisText(netAnalysis), 'utf8'))
  return {
    schema: NET_ANALYSIS_RESULT_SCHEMA,
    campaign_id: input.campaignId,
    net_analysis: netAnalysis,
    artifacts: { json: json.ref, text: text.ref },
  }
}
