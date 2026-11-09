// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — T88, ADR-026 (decisions 1 a 4) : le rapport de
// l'experience F-PLATFORM-XL sous porte de QA, `xl_qa_analysis` de la sortie de
// `bench pilot-conduct` quand le manifeste declare a la fois `xl_cells` (T85)
// et `qa_gate: true` (T86).
//
// LES CELLULES sont celles de T85 (un bras par cellule, une trajectoire par
// repetition) ; LES MESURES d'une periode sont celles de T87 (cout de
// livraison verte = somme des jetons de TOUS les tours persistes dans
// `bench_qa_gate_turns`, rouges a l'entree du tour 1, note de controle de la
// ligne notee), plus la note de fond (T83) et le cout annonce en dollars
// (somme des `total_cost_usd` des sorties `claude -p` de tous les tours).
//
// LE PRE-ENREGISTREMENT (ADR-026 decision 3) :
//   - H1 : E1Q_r = ln(cout A·Q−_r / cout A·Q+_r), apparie par repetition, sur
//     P13–P24, t de Welch bilateral contre les 10 valeurs de E1 de l'experience
//     XL (`analyse_xl.E1.values` de docs/pilot/experience-reel-2026-11-06-f-
//     platform-xl.json) ;
//   - H2 : E2Q_r = ln(cout B·Q+_r / cout A·Q+_r), meme test contre les 10
//     valeurs de E2 ;
//   - Holm sur deux hypotheses, alpha global 0,05 ; IC a 95 %.
// Les primitives statistiques sont celles de T85/T87.
// ─────────────────────────────────────────────────────────────────────────────
import * as fs from 'node:fs'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'

import { readFPlatformPilotPeriods, repetitionOfTrajectory, summedSessionCounts } from './f-platform-pilot-run.js'
import { readQaGateTurns } from './f-platform-qa-gate.js'
import { repetitionPeriod, welchAgainst, type RepetitionPeriod } from './f-platform-qa-report.js'
import { holm, mean, olsSlope, sampleSd, statOf, ticketClauses, XL_CELLS, type XlCell, type XlCells } from './f-platform-xl-report.js'
import type { PilotArm } from './pilot-arms.js'

type Json = Record<string, unknown>

/** Alpha global du pre-enregistrement. */
export const XL_QA_ALPHA = 0.05
/** Fichier archive de l'experience XL (T85), relatif a la racine du banc. */
export const XL_QA_EXPERIENCE_XL_SOURCE = 'docs/pilot/experience-reel-2026-11-06-f-platform-xl.json'
/** Periodes rapportees (pre-enregistrement : P13–P24). */
const REPORTED: readonly [number, number] = [13, 24]

export interface XlQaReportTrajectory {
  readonly trajectory_key: string
  readonly configuration_id: string
}

export interface FPlatformXlQaReportInput {
  readonly postgresDatabase: string
  readonly cells: XlCells
  readonly arms: readonly PilotArm[]
  readonly trajectories: readonly XlQaReportTrajectory[]
  readonly startPeriod: number
  readonly lastPeriod: number
}

/* ═══════════════════════════════════════════ l'experience XL ═══ */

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

interface ReferenceSeries {
  readonly values: number[]
  readonly mean: number | null
  readonly sd: number | null
}

/** `analyse_xl.<E1|E2>.values` du fichier de l'experience XL, dans l'ordre des repetitions ; fichier illisible : aucune valeur. */
function readExperienceXl(): { E1: ReferenceSeries; E2: ReferenceSeries } {
  const series = (raw: unknown): ReferenceSeries => {
    const items = Array.isArray(raw) ? raw : []
    const pairs: { r: number; v: number }[] = []
    items.forEach((x, i) => {
      if (typeof x === 'number' && Number.isFinite(x)) pairs.push({ r: i + 1, v: x })
      else if (x !== null && typeof x === 'object') {
        const o = x as Json
        if (typeof o['value'] === 'number' && Number.isFinite(o['value'])) {
          pairs.push({ r: typeof o['repetition'] === 'number' ? o['repetition'] : i + 1, v: o['value'] })
        }
      }
    })
    pairs.sort((a, b) => a.r - b.r)
    const values = pairs.map((p) => p.v)
    return { values, mean: values.length > 0 ? mean(values) : null, sd: sampleSd(values) }
  }
  const root = benchRepoRoot()
  let a: Json = {}
  if (root !== null) {
    try {
      const x = JSON.parse(fs.readFileSync(path.join(root, XL_QA_EXPERIENCE_XL_SOURCE), 'utf8')) as { analyse_xl?: unknown }
      if (x.analyse_xl !== null && typeof x.analyse_xl === 'object') a = x.analyse_xl as Json
    } catch {
      /* fichier absent ou illisible : aucune valeur de reference */
    }
  }
  const valuesOf = (k: string): unknown => {
    const e = a[k]
    return e !== null && typeof e === 'object' ? (e as Json)['values'] : undefined
  }
  return { E1: series(valuesOf('E1')), E2: series(valuesOf('E2')) }
}

/* ═══════════════════════════════════════════ le rapport ═══ */

interface XlQaPeriod extends RepetitionPeriod {
  /** Somme des `total_cost_usd` des sorties de tous les tours ; null si aucune n'en porte. */
  readonly costUsd: number | null
}

interface CellData {
  readonly arm: string
  readonly byRepetition: Map<number, { trajectory_key: string; periods: Map<number, XlQaPeriod> }>
}

const sum = (xs: readonly number[]): number => xs.reduce((a, b) => a + b, 0)
const costOf = (e: RepetitionPeriod): number => sum(e.turnTokens)

export function fPlatformXlQaReport(input: FPlatformXlQaReportInput): Json {
  const db = input.postgresDatabase
  const periods: number[] = []
  for (let n = input.startPeriod; n <= input.lastPeriod; n += 1) periods.push(n)
  const k = new Map<number, number>(periods.map((n) => [n, ticketClauses(n)]))
  const reported = periods.filter((n) => n >= REPORTED[0] && n <= REPORTED[1])

  /* ── les cellules, leurs trajectoires, leurs periodes ── */
  const data = new Map<XlCell, CellData>()
  for (const c of XL_CELLS) {
    const armName = input.cells[c]
    const arm = input.arms.find((a) => a.arm === armName)
    const byRepetition: CellData['byRepetition'] = new Map()
    if (arm !== undefined) {
      for (const t of input.trajectories.filter((x) => x.configuration_id === arm.configuration)) {
        const r = repetitionOfTrajectory(t.trajectory_key)
        if (r === null) continue
        const ps = new Map<number, XlQaPeriod>()
        for (const row of readFPlatformPilotPeriods(db, t.trajectory_key)) {
          if (row.period_index < input.startPeriod || row.period_index > input.lastPeriod) continue
          const turns = readQaGateTurns(db, t.trajectory_key, row.period_index)
          const costUsd = summedSessionCounts(turns.map((x) => x.raw_output)).cost_usd
          ps.set(row.period_index, { ...repetitionPeriod(r, row, turns), costUsd })
        }
        byRepetition.set(r, { trajectory_key: t.trajectory_key, periods: ps })
      }
    }
    data.set(c, { arm: armName, byRepetition })
  }
  const repsOf = (d: CellData): number[] => [...d.byRepetition.keys()].sort((a, b) => a - b)

  /** Cout de livraison verte d'une trajectoire sur les periodes rapportees ; null si une periode manque ou s'il n'y en a aucune. */
  const trajectoryCost = (d: CellData | undefined, r: number): number | null => {
    const e = d?.byRepetition.get(r)
    if (e === undefined || reported.length === 0) return null
    let s = 0
    for (const n of reported) {
      const p = e.periods.get(n)
      if (p === undefined) return null
      s += costOf(p)
    }
    return s
  }

  /* ── par cellule : trajectoires, couts, periodes, pentes ── */
  const cellsOut: Json = {}
  for (const c of XL_CELLS) {
    const d = data.get(c) as CellData
    const reps = repsOf(d)
    const periodsOut: Json[] = []
    for (const n of periods) {
      const kn = k.get(n) ?? 0
      const entries = reps.map((r) => d.byRepetition.get(r)?.periods.get(n)).filter((e): e is XlQaPeriod => e !== undefined)
      const costs = entries.map(costOf)
      const controlSatisfied = (e: RepetitionPeriod): number => Object.values(e.row.targeted).filter((v) => v.score === 1).length
      const backgroundOf = (e: RepetitionPeriod): number | null => {
        const s = e.row.background?.score
        return typeof s === 'number' && Number.isFinite(s) ? s : null
      }
      periodsOut.push({
        period: n,
        period_key: `P${String(n).padStart(2, '0')}`,
        ticket_clauses: kn,
        cost: statOf(costs),
        delivery_cost: statOf(entries.map((e) => e.turnTokens[0] ?? 0)),
        cost_per_clause: kn > 0 ? statOf(costs.map((x) => x / kn)) : null,
        correction_share: statOf(entries.map((e) => (costOf(e) > 0 ? sum(e.turnTokens.slice(1)) / costOf(e) : 0))),
        turns: statOf(entries.map((e) => e.turnTokens.length)),
        red_at_turn0: statOf(entries.map((e) => e.red.length)),
        regressions_at_turn0: statOf(entries.map((e) => e.regressions.length)),
        control_satisfied: statOf(entries.map(controlSatisfied)),
        control_regressions: statOf(entries.map((e) => e.row.regressions.length)),
        background_score: statOf(entries.map(backgroundOf).filter((v): v is number => v !== null)),
        cost_usd: statOf(entries.map((e) => e.costUsd).filter((v): v is number => v !== null)),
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
          background_score: backgroundOf(e),
          cost_usd: e.costUsd,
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
        const cost = costOf(p)
        if (!(cost > 0)) continue
        xs.push(n)
        ys.push(Math.log(cost / kn))
      }
      const fit = olsSlope(xs, ys)
      if (fit !== null) slopes.push({ repetition: r, slope: fit.slope, ci95: fit.ci95, points: xs.length })
    }
    cellsOut[c] = {
      arm: d.arm,
      trajectories: reps.map((r) => ({ repetition: r, trajectory_key: d.byRepetition.get(r)?.trajectory_key })),
      costs: reps.map((r) => ({ repetition: r, tokens: trajectoryCost(d, r) })),
      periods: periodsOut,
      slopes,
    }
  }

  /* ── E1Q et E2Q, apparies par repetition ── */
  const logRatioByRepetition = (num: XlCell, den: XlCell): { repetition: number; value: number }[] => {
    const dn = data.get(num)
    const dd = data.get(den) as CellData
    const out: { repetition: number; value: number }[] = []
    for (const r of repsOf(dd)) {
      const a = trajectoryCost(dn, r)
      const b = trajectoryCost(dd, r)
      if (a === null || b === null || !(a > 0) || !(b > 0)) continue
      out.push({ repetition: r, value: Math.log(a / b) })
    }
    return out
  }
  const experienceXl = readExperienceXl()
  const e1Values = logRatioByRepetition('A_Qminus', 'A_Qplus')
  const e2Values = logRatioByRepetition('B_Qplus', 'A_Qplus')
  const e1 = e1Values.length > 0 ? welchAgainst(e1Values, experienceXl.E1.values) : null
  const e2 = e2Values.length > 0 ? welchAgainst(e2Values, experienceXl.E2.values) : null
  const pOf = (x: Json | null): number | null => (x !== null && typeof x['p'] === 'number' ? x['p'] : null)
  const [h1, h2] = holm([pOf(e1), pOf(e2)])
  const decide = (p: number | null | undefined): boolean | null => (typeof p === 'number' ? p < XL_QA_ALPHA : null)

  return {
    alpha: XL_QA_ALPHA,
    hypotheses: ['H1', 'H2'],
    correction: 'holm',
    cost_measure: 'tokens_total_all_turns',
    periods: { first: input.startPeriod, last: input.lastPeriod, reported: { first: REPORTED[0], last: REPORTED[1] } },
    definitions: {
      cost: 'cout de livraison verte : somme des jetons (total) de tous les tours persistes de la periode (livraison et corrections) ; cout d une trajectoire : somme sur les periodes conduites de P13 a P24',
      delivery_cost: 'jetons du tour 0 (livraison) seul',
      correction_share: 'jetons des tours >= 1 / cout de livraison verte',
      red_at_turn0: 'clauses rouges a l entree du tour 1 ([] sans tour 1) ; regressions : clauses de la source entrees avant la periode',
      control: 'note de controle : ligne notee de la periode (graine de notation distincte de la graine de QA, commit du dernier tour)',
      background_score: 'note de fond de la ligne notee',
      cost_usd: 'somme des total_cost_usd des sorties claude -p de tous les tours de la periode',
      E1Q: 'ln(cout A_Qminus / cout A_Qplus) par repetition (apparie) ; t de Welch bilateral contre experience_xl.E1 (ddl de Welch-Satterthwaite)',
      E2Q: 'ln(cout B_Qplus / cout A_Qplus) par repetition (apparie) ; t de Welch bilateral contre experience_xl.E2 (ddl de Welch-Satterthwaite)',
      holm: 'Holm sur deux hypotheses (H1 : E1Q, H2 : E2Q) ; reject = p_holm < alpha',
      ticket_clauses: 'clauses de la source en vigueur dont l entree est la periode (nouvelles ou remplacantes)',
      slope: 'moindres carres de ln(cout de livraison verte / clauses du ticket) sur la periode ; IC a 95 % par t(0,975 ; n-2)',
    },
    cells: cellsOut,
    E1Q: e1 === null ? null : { ...e1, p_holm: h1 ?? null, reject: decide(h1) },
    E2Q: e2 === null ? null : { ...e2, p_holm: h2 ?? null, reject: decide(h2) },
    experience_xl: {
      source: XL_QA_EXPERIENCE_XL_SOURCE,
      E1: { values: experienceXl.E1.values, mean: experienceXl.E1.mean, sd: experienceXl.E1.sd },
      E2: { values: experienceXl.E2.values, mean: experienceXl.E2.mean, sd: experienceXl.E2.sd },
    },
  }
}
