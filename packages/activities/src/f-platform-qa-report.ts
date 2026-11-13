// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — T87, ADR-025 (décisions 4, 5 et 7) : le rapport de
// l'expérience F-PLATFORM-QA, `qa_analysis` de la sortie de
// `bench pilot-conduct` quand le manifeste déclare `qa_gate: true`.
//
// LA NOTE DE CONTRÔLE (décision 5) est la ligne notée de la période dans
// `bench_f_platform_pilot_periods` (T76), écrite par `controlFPlatformPilotPeriod`
// APRÈS la porte verte (`gateAndScoreFPlatformPeriod`, pilot-conduct.ts), sur le
// commit du DERNIER tour persisté, avec la graine de notation `fPlatformSeedOf`
// (préfixe `t76-seed`) — séquences ciblées ET flux différentiels — jamais la
// graine de QA (`fPlatformQaSeedOf`, préfixe `t86-qa-seed`) dont sont tirés les
// rapports remis au candidat. Ce module ne fait que la relire.
//
// LE COÛT (décision 4) : coût de livraison verte d'une période = somme des
// jetons (`total`) de TOUS ses tours persistés (`bench_qa_gate_turns`, T86) ;
// jetons de correction = ceux des tours >= 1.
//
// LE PRÉ-ENREGISTREMENT (docs/pilot/experience-f-platform-qa-preenregistrement.md) :
//   - H1 : D_r = ln(B/A sur P13–P24) − ln(B/A sur P1–P12), t APPARIÉ bilatéral ;
//   - H2 : G_r = ln(B/A cumulé sur P1–P24), t de Welch bilatéral contre les 10
//     valeurs ln(B/A cumulé) de l'expérience 1 (docs/pilot/experience-reel-
//     2026-11-03-f-platform.json) ;
//   - Holm sur deux hypothèses, alpha global 0,05 ; IC à 95 % ;
//   - critères secondaires par bras et par période (décision 7).
// Les primitives statistiques sont celles de T85 (f-platform-xl-report.ts).
// ─────────────────────────────────────────────────────────────────────────────
import { PLATFORM_CLAUSES_IN_FORCE } from '@bench/scenario'

import { fPlatformSessionCost, readFPlatformPilotPeriods, repetitionOfTrajectory, type FPlatformPilotPeriodRecord } from './f-platform-pilot-run.js'
import { readQaGateTurns, type QaGateTurn } from './f-platform-qa-gate.js'
import {
  holm,
  mean,
  olsSlope,
  readExperience1,
  sampleSd,
  statOf,
  studentQuantile,
  studentTwoSidedP,
  ticketClauses,
  XL_EXPERIENCE_1_SOURCE,
} from './f-platform-xl-report.js'
import type { PilotArm } from './pilot-arms.js'

type Json = Record<string, unknown>

/** Alpha global du pré-enregistrement. */
export const QA_ALPHA = 0.05
/** Bras de référence et de traitement (comme le rapport B/A de T76). */
const REFERENCE_ARM = 'A'
const TREATMENT_ARM = 'B'
/** Moitiés de l'expérience (pré-enregistrement). */
const EARLY: readonly [number, number] = [1, 12]
const LATE: readonly [number, number] = [13, 24]
const ALL: readonly [number, number] = [1, 24]

export interface QaReportTrajectory {
  readonly trajectory_key: string
  readonly configuration_id: string
}

export interface FPlatformQaReportInput {
  readonly postgresDatabase: string
  readonly arms: readonly PilotArm[]
  readonly trajectories: readonly QaReportTrajectory[]
  readonly startPeriod: number
  readonly lastPeriod: number
}

/** Période d'entrée en vigueur d'une clause (champ `enters` de la source) ; null si inconnue. */
const ENTERS = new Map<string, number>(
  PLATFORM_CLAUSES_IN_FORCE.flatMap((c): [string, number][] => {
    const m = /^P?(\d{1,2})$/i.exec(String(c.enters).trim())
    return m === null ? [] : [[c.id, Number(m[1])]]
  }),
)

export interface RepetitionPeriod {
  readonly repetition: number
  /** Jetons de chaque tour, dans l'ordre des tours (tour 0 = livraison). */
  readonly turnTokens: readonly number[]
  readonly red: readonly string[]
  readonly regressions: readonly string[]
  readonly row: FPlatformPilotPeriodRecord
}

/** Les mesures d'une répétition à une période, depuis les tours et la ligne notée. */
export function repetitionPeriod(repetition: number, row: FPlatformPilotPeriodRecord, turns: readonly QaGateTurn[]): RepetitionPeriod {
  const n = row.period_index
  // Sans tour persisté (aucune porte), la période coûte les jetons de sa ligne.
  const turnTokens = turns.length > 0 ? turns.map((t) => fPlatformSessionCost(t.tokens)) : [fPlatformSessionCost(row.tokens)]
  const turn1 = turns.find((t) => t.turn === 1)
  const red = [...new Set(turn1 === undefined ? [] : turn1.red_clauses)].sort()
  // Dont régressions : clauses entrées en vigueur AVANT la période.
  const regressions = red.filter((c) => {
    const e = ENTERS.get(c)
    return e !== undefined && e < n
  })
  return { repetition, turnTokens, red, regressions, row }
}

const sum = (xs: readonly number[]): number => xs.reduce((a, b) => a + b, 0)
const costOf = (e: RepetitionPeriod): number => sum(e.turnTokens)

interface ArmData {
  readonly arm: string
  /** répétition -> (trajectoire, période -> mesures) */
  readonly byRepetition: Map<number, { trajectory_key: string; periods: Map<number, RepetitionPeriod> }>
}

/** t apparié (un échantillon) : moyenne, sd, IC, t, ddl, p ; champs nuls sous deux valeurs ou sd nulle. Repris par T95. */
export function oneSampleT(values: readonly { repetition: number; value: number }[]): Json {
  const xs = values.map((v) => v.value)
  const n = xs.length
  const m = n > 0 ? mean(xs) : null
  const sd = sampleSd(xs)
  if (m === null || sd === null || !(sd > 0)) return { values, n, mean: m, sd, ci95: null, t: null, df: null, p: null }
  const se = sd / Math.sqrt(n)
  const df = n - 1
  const t = m / se
  const tq = studentQuantile(0.975, df)
  return { values, n, mean: m, sd, se, ci95: [m - tq * se, m + tq * se], t, df, p: studentTwoSidedP(t, df) }
}

/** G : IC de sa moyenne seule, puis t de Welch (ddl de Welch-Satterthwaite) contre l'expérience 1. */
export function welchAgainst(values: readonly { repetition: number; value: number }[], reference: readonly number[]): Json {
  const xs = values.map((v) => v.value)
  const nG = xs.length
  const mG = nG > 0 ? mean(xs) : null
  const sG = sampleSd(xs)
  const base: Json = { values, n: nG, mean: mG, sd: sG, ci95: null }
  if (mG !== null && sG !== null && sG > 0) {
    const se = sG / Math.sqrt(nG)
    const tq = studentQuantile(0.975, nG - 1)
    base['ci95'] = [mG - tq * se, mG + tq * se]
  }
  const n1 = reference.length
  const m1 = n1 > 0 ? mean(reference) : null
  const s1 = sampleSd(reference)
  const none = { reference_mean: m1, difference: null, difference_ci95: null, t: null, df: null, p: null }
  if (mG === null || sG === null || m1 === null || s1 === null) return { ...base, ...none }
  const vG = (sG * sG) / nG
  const v1 = (s1 * s1) / n1
  const se = Math.sqrt(vG + v1)
  const difference = mG - m1
  if (!(se > 0)) return { ...base, ...none, difference }
  const t = difference / se
  const df = (vG + v1) ** 2 / ((vG * vG) / (nG - 1) + (v1 * v1) / (n1 - 1))
  const tq = studentQuantile(0.975, df)
  return {
    ...base,
    reference_mean: m1,
    difference,
    difference_ci95: [difference - tq * se, difference + tq * se],
    se,
    t,
    df,
    p: studentTwoSidedP(t, df),
  }
}

export function fPlatformQaReport(input: FPlatformQaReportInput): Json {
  const db = input.postgresDatabase
  const periods: number[] = []
  for (let n = input.startPeriod; n <= input.lastPeriod; n += 1) periods.push(n)
  const k = new Map<number, number>(periods.map((n) => [n, ticketClauses(n)]))

  /* ── les bras, leurs trajectoires, leurs périodes ── */
  const data = new Map<string, ArmData>()
  for (const arm of input.arms) {
    const byRepetition: ArmData['byRepetition'] = new Map()
    for (const t of input.trajectories.filter((x) => x.configuration_id === arm.configuration)) {
      const r = repetitionOfTrajectory(t.trajectory_key)
      if (r === null) continue
      const ps = new Map<number, RepetitionPeriod>()
      for (const row of readFPlatformPilotPeriods(db, t.trajectory_key)) {
        if (row.period_index < input.startPeriod || row.period_index > input.lastPeriod) continue
        ps.set(row.period_index, repetitionPeriod(r, row, readQaGateTurns(db, t.trajectory_key, row.period_index)))
      }
      byRepetition.set(r, { trajectory_key: t.trajectory_key, periods: ps })
    }
    data.set(arm.arm, { arm: arm.arm, byRepetition })
  }
  const repsOf = (d: ArmData): number[] => [...d.byRepetition.keys()].sort((a, b) => a - b)

  /** Coût de livraison verte sur [a, b] ∩ périodes conduites ; null si une période manque ou si l'intervalle est vide. */
  const rangeCost = (d: ArmData | undefined, r: number, [a, b]: readonly [number, number]): number | null => {
    const e = d?.byRepetition.get(r)
    if (e === undefined) return null
    const ns = periods.filter((n) => n >= a && n <= b)
    if (ns.length === 0) return null
    let s = 0
    for (const n of ns) {
      const p = e.periods.get(n)
      if (p === undefined) return null
      s += costOf(p)
    }
    return s
  }

  /* ── par bras : trajectoires, coûts, périodes, pentes ── */
  const armsOut: Json = {}
  for (const d of data.values()) {
    const reps = repsOf(d)
    const periodsOut: Json[] = []
    for (const n of periods) {
      const kn = k.get(n) ?? 0
      const entries = reps.map((r) => d.byRepetition.get(r)?.periods.get(n)).filter((e): e is RepetitionPeriod => e !== undefined)
      const costs = entries.map(costOf)
      const controlSatisfied = (e: RepetitionPeriod): number => Object.values(e.row.targeted).filter((v) => v.score === 1).length
      periodsOut.push({
        period: n,
        period_key: `P${String(n).padStart(2, '0')}`,
        ticket_clauses: kn,
        cost: statOf(costs),
        cost_per_clause: kn > 0 ? statOf(costs.map((c) => c / kn)) : null,
        correction_share: statOf(entries.map((e) => (costOf(e) > 0 ? sum(e.turnTokens.slice(1)) / costOf(e) : 0))),
        turns: statOf(entries.map((e) => e.turnTokens.length)),
        red_at_turn0: statOf(entries.map((e) => e.red.length)),
        regressions_at_turn0: statOf(entries.map((e) => e.regressions.length)),
        control_satisfied: statOf(entries.map(controlSatisfied)),
        control_regressions: statOf(entries.map((e) => e.row.regressions.length)),
        repetitions: entries.map((e) => ({
          repetition: e.repetition,
          tokens: costOf(e),
          delivery_tokens: e.turnTokens[0] ?? 0,
          correction_tokens: sum(e.turnTokens.slice(1)),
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
        })),
      })
    }
    const slopes: Json[] = []
    for (const r of reps) {
      const ps = d.byRepetition.get(r)?.periods
      const xs: number[] = []
      const ys: number[] = []
      for (const n of periods) {
        const p = ps?.get(n)
        const kn = k.get(n) ?? 0
        if (p === undefined || kn <= 0) continue
        const c = costOf(p)
        if (!(c > 0)) continue
        xs.push(n)
        ys.push(Math.log(c / kn))
      }
      const fit = olsSlope(xs, ys)
      if (fit !== null) slopes.push({ repetition: r, slope: fit.slope, ci95: fit.ci95, points: xs.length })
    }
    armsOut[d.arm] = {
      trajectories: reps.map((r) => ({ repetition: r, trajectory_key: d.byRepetition.get(r)?.trajectory_key })),
      costs: reps.map((r) => ({
        repetition: r,
        early: rangeCost(d, r, EARLY),
        late: rangeCost(d, r, LATE),
        total: rangeCost(d, r, ALL),
      })),
      periods: periodsOut,
      slopes,
    }
  }

  /* ── D et G, par répétition (périodes P1–P24 complètes) ── */
  const complete = input.startPeriod <= ALL[0] && input.lastPeriod >= ALL[1]
  const dA = data.get(REFERENCE_ARM)
  const dB = data.get(TREATMENT_ARM)
  const pairedReps = dA === undefined || dB === undefined ? [] : repsOf(dA).filter((r) => dB.byRepetition.has(r))
  const logRatio = (r: number, range: readonly [number, number]): number | null => {
    const a = rangeCost(dA, r, range)
    const b = rangeCost(dB, r, range)
    return a === null || b === null || !(a > 0) || !(b > 0) ? null : Math.log(b / a)
  }
  const dValues: { repetition: number; value: number }[] = []
  const gValues: { repetition: number; value: number }[] = []
  if (complete) {
    for (const r of pairedReps) {
      const early = logRatio(r, EARLY)
      const late = logRatio(r, LATE)
      if (early !== null && late !== null) dValues.push({ repetition: r, value: late - early })
      const all = logRatio(r, ALL)
      if (all !== null) gValues.push({ repetition: r, value: all })
    }
  }
  const experience1 = readExperience1(ALL[0], ALL[1])
  const d = dValues.length > 0 ? oneSampleT(dValues) : null
  const g = gValues.length > 0 ? welchAgainst(gValues, experience1.values) : null
  const pOf = (x: Json | null): number | null => (x !== null && typeof x['p'] === 'number' ? x['p'] : null)
  const [hD, hG] = holm([pOf(d), pOf(g)])
  const decide = (p: number | null | undefined): boolean | null => (typeof p === 'number' ? p < QA_ALPHA : null)

  return {
    alpha: QA_ALPHA,
    hypotheses: ['H1', 'H2'],
    correction: 'holm',
    cost_measure: 'tokens_total_all_turns',
    reference_arm: REFERENCE_ARM,
    treatment_arm: TREATMENT_ARM,
    periods: { first: input.startPeriod, last: input.lastPeriod },
    definitions: {
      cost: 'cout de livraison verte : somme des jetons (total) de tous les tours persistes de la periode (livraison et corrections)',
      correction_share: 'jetons des tours >= 1 / cout de livraison verte',
      red_at_turn0: 'clauses rouges a l entree du tour 1 ([] sans tour 1) ; regressions : celles entrees en vigueur avant la periode',
      control: 'note de controle : ligne notee de la periode (graine de notation distincte de la graine de QA, commit du dernier tour)',
      D: 'ln(B/A sur P13-P24) - ln(B/A sur P1-P12) par repetition ; t apparie bilateral, ddl n-1',
      G: 'ln(B/A cumule sur P1-P24) par repetition ; t de Welch bilateral contre experience1 (ddl de Welch-Satterthwaite)',
      holm: 'Holm sur deux hypotheses (H1 : D, H2 : G) ; reject = p_holm < alpha',
      ticket_clauses: 'clauses de la source en vigueur dont l entree est la periode (nouvelles ou remplacantes)',
      slope: 'moindres carres de ln(cout de livraison verte / clauses du ticket) sur la periode ; IC a 95 % par t(0,975 ; n-2)',
    },
    arms: armsOut,
    D: d === null ? null : { ...d, p_holm: hD ?? null, reject: decide(hD) },
    G: g === null ? null : { ...g, p_holm: hG ?? null, reject: decide(hG) },
    experience1: { source: XL_EXPERIENCE_1_SOURCE, values: experience1.values, mean: experience1.mean, sd: experience1.sd },
  }
}
