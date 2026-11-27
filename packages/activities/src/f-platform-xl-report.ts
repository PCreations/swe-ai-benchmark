// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — T85, ADR-024 (bloc T85) : le rapport de l'experience
// F-PLATFORM-XL, calcule depuis les lignes notees persistees
// (`bench_f_platform_pilot_periods`, T76/T83) d'une campagne
// `bench pilot-conduct --provider claude-cli --live`.
//
// LES CELLULES. Champ ADDITIF du manifeste `bench.pilot.manifest/1` :
//
//   xl_cells: { "A_Qplus": "<bras>", "A_Qminus": "<bras>", "B_Qplus": "<bras>" }
//
// chaque valeur nomme un bras (`arms[i].arm`, T76) qui porte sa base
// (`arms[i].base`, T82) et sa consigne. Une cellule est donc un bras ; ses
// trajectoires sont celles de la configuration du bras, une par repetition.
//
// LE PRE-ENREGISTREMENT (docs/pilot/experience-f-platform-xl-preenregistrement.md) :
//   - cout d'une session : total de ses jetons, toutes categories ; cout d'une
//     trajectoire : somme sur les periodes rapportees (P13..P24) ;
//   - H1 : E1_r = ln(cout A·Q−_r / cout A·Q+_r), t APPARIE bilateral sur les
//     repetitions ;
//   - H2 : E2_r = ln(cout B·Q+_r / cout A·Q+_r), compare par t de Welch
//     bilateral aux 10 valeurs ln(B/A sur P13–P24) de l'experience 1, lues
//     dans docs/pilot/experience-reel-2026-11-03-f-platform.json ;
//   - correction de Holm sur DEUX hypotheses, alpha global 0,05 ; IC a 95 % ;
//   - cout par feature : par cellule et par periode, cout {mean,min,max}, cout
//     par clause du ticket (clauses entrees a la periode, nouvelles ou
//     remplacantes), note de fond, regressions ; par repetition, pente de
//     ln(jetons par clause) sur les periodes (moindres carres) et son IC.
// ─────────────────────────────────────────────────────────────────────────────
import * as fs from 'node:fs'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'

import { PLATFORM_CLAUSES_IN_FORCE } from '@bench/scenario'

import { fPlatformSessionCost, readFPlatformPilotPeriods, repetitionOfTrajectory, type FPlatformPilotPeriodRecord } from './f-platform-pilot-run.js'
import type { PilotArm } from './pilot-arms.js'

type Json = Record<string, unknown>

export const XL_CELLS = ['A_Qplus', 'A_Qminus', 'B_Qplus'] as const
export type XlCell = (typeof XL_CELLS)[number]
export type XlCells = Readonly<Record<XlCell, string>>

/** Alpha global du pre-enregistrement. */
export const XL_ALPHA = 0.05
/** Fichier archive de l'experience 1, relatif a la racine du banc. */
export const XL_EXPERIENCE_1_SOURCE = 'docs/pilot/experience-reel-2026-11-03-f-platform.json'
/** Periodes de l'experience 1 comparees (pre-enregistrement : P13–P24). */
const EXPERIENCE_1_FIRST_PERIOD = 13
const EXPERIENCE_1_LAST_PERIOD = 24

/* ═══════════════════════════════════════════ le champ de manifeste ═══ */

/**
 * Lit et valide `xl_cells` : absent, `null` (aucun rapport XL). Sinon un objet
 * portant exactement les trois cellules, chacune nommant un bras DECLARE,
 * distinct, et portant une base (T82). Toute autre forme est refusee avant
 * toute ecriture et toute session.
 */
export function parseXlCells(raw: unknown, arms: readonly PilotArm[]): XlCells | null {
  if (raw === undefined || raw === null) return null
  if (typeof raw !== 'object' || Array.isArray(raw)) {
    throw new Error('bench pilot-conduct refusé : `xl_cells` doit être un objet { A_Qplus, A_Qminus, B_Qplus }')
  }
  const o = raw as Record<string, unknown>
  const extra = Object.keys(o).filter((k) => !(XL_CELLS as readonly string[]).includes(k))
  if (extra.length > 0) throw new Error(`bench pilot-conduct refusé : xl_cells porte des cellules inconnues ${JSON.stringify(extra)}`)
  const out: Partial<Record<XlCell, string>> = {}
  for (const c of XL_CELLS) {
    const v = o[c]
    if (typeof v !== 'string' || v === '') throw new Error(`bench pilot-conduct refusé : xl_cells.${c} doit nommer un bras`)
    const arm = arms.find((a) => a.arm === v)
    if (arm === undefined) throw new Error(`bench pilot-conduct refusé : xl_cells.${c}=${JSON.stringify(v)} n'est pas un bras déclaré dans arms`)
    if (arm.base === undefined) throw new Error(`bench pilot-conduct refusé : xl_cells.${c} : le bras ${JSON.stringify(v)} ne porte pas de base`)
    if (Object.values(out).includes(v)) throw new Error(`bench pilot-conduct refusé : xl_cells : le bras ${JSON.stringify(v)} sert deux cellules`)
    out[c] = v
  }
  return out as XlCells
}

/* ═══════════════════════════════════════════ statistique (pure) ═══ */

export function mean(xs: readonly number[]): number {
  return xs.reduce((s, v) => s + v, 0) / xs.length
}

/** Ecart-type d'echantillon (denominateur n−1) ; null sous deux valeurs. */
export function sampleSd(xs: readonly number[]): number | null {
  if (xs.length < 2) return null
  const m = mean(xs)
  return Math.sqrt(xs.reduce((s, v) => s + (v - m) ** 2, 0) / (xs.length - 1))
}

export function statOf(xs: readonly number[]): { mean: number; min: number; max: number } | null {
  if (xs.length === 0) return null
  return { mean: mean(xs), min: Math.min(...xs), max: Math.max(...xs) }
}

/** ln Γ(x), x > 0 (Lanczos, g = 7, 9 coefficients). */
function logGamma(x: number): number {
  const g = 7
  const c = [
    0.99999999999980993, 676.5203681218851, -1259.1392167224028, 771.32342877765313, -176.61502916214059, 12.507343278686905,
    -0.13857109526572012, 9.9843695780195716e-6, 1.5056327351493116e-7,
  ]
  if (x < 0.5) return Math.log(Math.PI / Math.sin(Math.PI * x)) - logGamma(1 - x)
  const z = x - 1
  let a = c[0] as number
  const t = z + g + 0.5
  for (let i = 1; i < g + 2; i += 1) a += (c[i] as number) / (z + i)
  return 0.5 * Math.log(2 * Math.PI) + (z + 0.5) * Math.log(t) - t + Math.log(a)
}

/** Fraction continue de la beta incomplete (Lentz modifie). */
function betaContinuedFraction(a: number, b: number, x: number): number {
  const TINY = 1e-300
  const EPS = 1e-16
  const qab = a + b
  const qap = a + 1
  const qam = a - 1
  let c = 1
  let d = 1 - (qab * x) / qap
  if (Math.abs(d) < TINY) d = TINY
  d = 1 / d
  let h = d
  for (let m = 1; m <= 10_000; m += 1) {
    const m2 = 2 * m
    let aa = (m * (b - m) * x) / ((qam + m2) * (a + m2))
    d = 1 + aa * d
    if (Math.abs(d) < TINY) d = TINY
    c = 1 + aa / c
    if (Math.abs(c) < TINY) c = TINY
    d = 1 / d
    h *= d * c
    aa = (-(a + m) * (qab + m) * x) / ((a + m2) * (qap + m2))
    d = 1 + aa * d
    if (Math.abs(d) < TINY) d = TINY
    c = 1 + aa / c
    if (Math.abs(c) < TINY) c = TINY
    d = 1 / d
    const del = d * c
    h *= del
    if (Math.abs(del - 1) < EPS) break
  }
  return h
}

/** Beta incomplete regularisee I_x(a, b). */
function regularizedIncompleteBeta(x: number, a: number, b: number): number {
  if (x <= 0) return 0
  if (x >= 1) return 1
  const lnFront = logGamma(a + b) - logGamma(a) - logGamma(b) + a * Math.log(x) + b * Math.log(1 - x)
  const front = Math.exp(lnFront)
  if (x < (a + 1) / (a + b + 2)) return (front * betaContinuedFraction(a, b, x)) / a
  return 1 - (front * betaContinuedFraction(b, a, 1 - x)) / b
}

/** p bilateral d'une statistique t a `df` ddl (df reel > 0) : I_{df/(df+t²)}(df/2, 1/2). */
export function studentTwoSidedP(t: number, df: number): number {
  if (!Number.isFinite(t)) return 0
  return regularizedIncompleteBeta(df / (df + t * t), df / 2, 0.5)
}

/** Quantile t_{q; df} (q > 0,5), par bisection sur le p bilateral. */
export function studentQuantile(q: number, df: number): number {
  const target = 2 * (1 - q)
  let lo = 0
  let hi = 1
  while (studentTwoSidedP(hi, df) > target) hi *= 2
  for (let i = 0; i < 200; i += 1) {
    const mid = (lo + hi) / 2
    if (mid === lo || mid === hi) break
    if (studentTwoSidedP(mid, df) > target) lo = mid
    else hi = mid
  }
  return (lo + hi) / 2
}

/** Pente des moindres carres ordinaires de y sur x et son IC a 95 % (t, n−2 ddl). */
export function olsSlope(xs: readonly number[], ys: readonly number[]): { slope: number; ci95: [number, number] } | null {
  const n = xs.length
  if (n < 3) return null
  const mx = mean(xs)
  const my = mean(ys)
  let sxx = 0
  let sxy = 0
  for (let i = 0; i < n; i += 1) {
    sxx += ((xs[i] as number) - mx) ** 2
    sxy += ((xs[i] as number) - mx) * ((ys[i] as number) - my)
  }
  if (sxx === 0) return null
  const slope = sxy / sxx
  const intercept = my - slope * mx
  let rss = 0
  for (let i = 0; i < n; i += 1) rss += ((ys[i] as number) - intercept - slope * (xs[i] as number)) ** 2
  const se = Math.sqrt(rss / (n - 2) / sxx)
  const tq = studentQuantile(0.975, n - 2)
  return { slope, ci95: [slope - tq * se, slope + tq * se] }
}

/* ═══════════════════════════════════════════ l'experience 1 ═══ */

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

export interface Experience1 {
  readonly source: string
  readonly values: number[]
  readonly mean: number | null
  readonly sd: number | null
}

/**
 * Les valeurs de reference de H2 : pour chaque repetition de l'experience 1,
 * ln( Σ_{Pfirst..Plast} tokens.total(B) / Σ_{Pfirst..Plast} tokens.total(A) ),
 * dans l'ordre des repetitions (T85 : P13..P24 ; T87 : P1..P24, cumule).
 * Fichier illisible : aucune valeur.
 */
export function readExperience1(firstPeriod = EXPERIENCE_1_FIRST_PERIOD, lastPeriod = EXPERIENCE_1_LAST_PERIOD): Experience1 {
  const root = benchRepoRoot()
  const values: number[] = []
  if (root !== null) {
    try {
      const x = JSON.parse(fs.readFileSync(path.join(root, XL_EXPERIENCE_1_SOURCE), 'utf8')) as {
        periodes?: { arm?: unknown; repetition?: unknown; period_index?: unknown; tokens?: { total?: unknown } }[]
      }
      const rows = (x.periodes ?? []).filter(
        (p) =>
          typeof p.period_index === 'number' &&
          p.period_index >= firstPeriod &&
          p.period_index <= lastPeriod &&
          typeof p.repetition === 'number' &&
          typeof p.tokens?.total === 'number',
      )
      const reps = [...new Set(rows.map((p) => p.repetition as number))].sort((a, b) => a - b)
      for (const r of reps) {
        const sum = (arm: string): number =>
          rows.filter((p) => p.arm === arm && p.repetition === r).reduce((s, p) => s + (p.tokens?.total as number), 0)
        const a = sum('A')
        const b = sum('B')
        if (a > 0 && b > 0) values.push(Math.log(b / a))
      }
    } catch {
      /* fichier absent ou illisible : aucune valeur de reference */
    }
  }
  return { source: XL_EXPERIENCE_1_SOURCE, values, mean: values.length > 0 ? mean(values) : null, sd: sampleSd(values) }
}

/* ═══════════════════════════════════════════ le rapport ═══ */

export interface XlReportTrajectory {
  readonly trajectory_key: string
  readonly configuration_id: string
}

export interface FPlatformXlReportInput {
  readonly postgresDatabase: string
  readonly cells: XlCells
  readonly arms: readonly PilotArm[]
  readonly trajectories: readonly XlReportTrajectory[]
  readonly startPeriod: number
  readonly lastPeriod: number
}

/** Clauses du ticket de la periode n : clauses de la source en vigueur dont l'entree est Pn (nouvelles ou remplacantes). */
export function ticketClauses(n: number): number {
  return PLATFORM_CLAUSES_IN_FORCE.filter((c) => {
    const m = /^P?(\d{1,2})$/i.exec(String(c.enters).trim())
    return m !== null && Number(m[1]) === n
  }).length
}

interface CellData {
  readonly arm: string
  /** repetition -> (trajectoire, periode -> ligne) */
  readonly byRepetition: Map<number, { trajectory_key: string; rows: Map<number, FPlatformPilotPeriodRecord> }>
}

/** Holm sur les hypotheses presentes (p non nul), dans l'ordre donne. */
export function holm(ps: readonly (number | null)[]): (number | null)[] {
  const idx = ps.map((p, i) => ({ p, i })).filter((e): e is { p: number; i: number } => e.p !== null)
  idx.sort((a, b) => a.p - b.p)
  const m = idx.length
  const out: (number | null)[] = ps.map(() => null)
  let running = 0
  idx.forEach((e, k) => {
    running = Math.max(running, Math.min(1, (m - k) * e.p))
    out[e.i] = running
  })
  return out
}

export function fPlatformXlReport(input: FPlatformXlReportInput): Json {
  const db = input.postgresDatabase
  const periods: number[] = []
  for (let n = input.startPeriod; n <= input.lastPeriod; n += 1) periods.push(n)

  /* ── les cellules et leurs lignes ── */
  const data = new Map<XlCell, CellData>()
  for (const c of XL_CELLS) {
    const armName = input.cells[c]
    const arm = input.arms.find((a) => a.arm === armName)
    const byRepetition: CellData['byRepetition'] = new Map()
    if (arm !== undefined) {
      for (const t of input.trajectories.filter((x) => x.configuration_id === arm.configuration)) {
        const r = repetitionOfTrajectory(t.trajectory_key)
        if (r === null) continue
        const rows = new Map<number, FPlatformPilotPeriodRecord>()
        for (const row of readFPlatformPilotPeriods(db, t.trajectory_key)) rows.set(row.period_index, row)
        byRepetition.set(r, { trajectory_key: t.trajectory_key, rows })
      }
    }
    data.set(c, { arm: armName, byRepetition })
  }
  const repsOf = (d: CellData): number[] => [...d.byRepetition.keys()].sort((a, b) => a - b)

  /** Cout d'une trajectoire sur les periodes rapportees ; null si une periode manque. */
  const trajectoryCost = (d: CellData, r: number): number | null => {
    const e = d.byRepetition.get(r)
    if (e === undefined) return null
    let s = 0
    for (const n of periods) {
      const row = e.rows.get(n)
      if (row === undefined) return null
      s += fPlatformSessionCost(row.tokens)
    }
    return s
  }

  const k = new Map<number, number>(periods.map((n) => [n, ticketClauses(n)]))

  /* ── par cellule : couts, periodes, pentes ── */
  const cellsOut: Json = {}
  for (const c of XL_CELLS) {
    const d = data.get(c) as CellData
    const reps = repsOf(d)
    const periodsOut: Json[] = []
    for (const n of periods) {
      const kn = k.get(n) ?? 0
      const entries = reps
        .map((r) => ({ r, row: d.byRepetition.get(r)?.rows.get(n) }))
        .filter((e): e is { r: number; row: FPlatformPilotPeriodRecord } => e.row !== undefined)
      const tokens = entries.map((e) => fPlatformSessionCost(e.row.tokens))
      const scores = entries.map((e) => e.row.background?.score).filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
      periodsOut.push({
        period: n,
        period_key: `P${String(n).padStart(2, '0')}`,
        ticket_clauses: kn,
        cost: statOf(tokens),
        cost_per_clause: kn > 0 ? statOf(tokens.map((t) => t / kn)) : null,
        background_score: statOf(scores),
        regressions: statOf(entries.map((e) => e.row.regressions.length)),
        repetitions: entries.map((e) => ({
          repetition: e.r,
          tokens: fPlatformSessionCost(e.row.tokens),
          background_score: e.row.background?.score ?? null,
          regressions: [...e.row.regressions],
        })),
      })
    }
    const slopes: Json[] = []
    for (const r of reps) {
      const rows = d.byRepetition.get(r)?.rows
      const xs: number[] = []
      const ys: number[] = []
      for (const n of periods) {
        const row = rows?.get(n)
        const kn = k.get(n) ?? 0
        if (row === undefined || kn <= 0) continue
        const t = fPlatformSessionCost(row.tokens)
        if (!(t > 0)) continue
        xs.push(n)
        ys.push(Math.log(t / kn))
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

  /* ── E1 et E2, par repetition ── */
  const logRatioByRepetition = (num: XlCell, den: XlCell): { repetition: number; value: number }[] => {
    const dn = data.get(num) as CellData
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

  // H1 : t apparie (un echantillon sur les differences de ln-couts).
  const e1Values = logRatioByRepetition('A_Qminus', 'A_Qplus')
  const e1 = ((): Json => {
    const xs = e1Values.map((v) => v.value)
    const n = xs.length
    const m = n > 0 ? mean(xs) : null
    const sd = sampleSd(xs)
    if (m === null || sd === null || sd === 0) return { values: e1Values, n, mean: m, sd, ci95: null, t: null, df: null, p: null }
    const se = sd / Math.sqrt(n)
    const df = n - 1
    const t = m / se
    const tq = studentQuantile(0.975, df)
    return { values: e1Values, n, mean: m, sd, se, ci95: [m - tq * se, m + tq * se], t, df, p: studentTwoSidedP(t, df) }
  })()

  // H2 : Welch contre les valeurs de l'experience 1.
  const experience1 = readExperience1()
  const e2Values = logRatioByRepetition('B_Qplus', 'A_Qplus')
  const e2 = ((): Json => {
    const xs = e2Values.map((v) => v.value)
    const n2 = xs.length
    const m2 = n2 > 0 ? mean(xs) : null
    const s2 = sampleSd(xs)
    const base: Json = { values: e2Values, n: n2, mean: m2, sd: s2 }
    if (m2 !== null && s2 !== null && s2 > 0) {
      const tq = studentQuantile(0.975, n2 - 1)
      const se = s2 / Math.sqrt(n2)
      base['ci95'] = [m2 - tq * se, m2 + tq * se]
    } else base['ci95'] = null
    const n1 = experience1.values.length
    const m1 = experience1.mean
    const s1 = experience1.sd
    if (m2 === null || s2 === null || m1 === null || s1 === null) {
      return { ...base, reference_mean: m1, difference: null, difference_ci95: null, t: null, df: null, p: null }
    }
    const v2 = (s2 * s2) / n2
    const v1 = (s1 * s1) / n1
    const se = Math.sqrt(v1 + v2)
    const difference = m2 - m1
    if (!(se > 0)) return { ...base, reference_mean: m1, difference, difference_ci95: null, t: null, df: null, p: null }
    const t = difference / se
    const df = (v1 + v2) ** 2 / ((v2 * v2) / (n2 - 1) + (v1 * v1) / (n1 - 1))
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
  })()

  // Holm sur DEUX hypotheses (H1, H2).
  const [h1, h2] = holm([typeof e1['p'] === 'number' ? e1['p'] : null, typeof e2['p'] === 'number' ? e2['p'] : null])
  const decide = (p: number | null | undefined): boolean | null => (typeof p === 'number' ? p < XL_ALPHA : null)

  return {
    alpha: XL_ALPHA,
    hypotheses: ['H1', 'H2'],
    correction: 'holm',
    cost_measure: 'tokens_total',
    periods: { first: input.startPeriod, last: input.lastPeriod },
    definitions: {
      cost: 'cout d une session : total de ses jetons, toutes categories ; cout d une trajectoire : somme sur les periodes rapportees',
      E1: 'ln(cout A_Qminus / cout A_Qplus) par repetition ; t apparie bilateral, ddl n-1',
      E2: 'ln(cout B_Qplus / cout A_Qplus) par repetition ; t de Welch bilateral contre experience1 (ddl de Welch-Satterthwaite)',
      holm: 'Holm sur deux hypotheses (H1, H2) ; reject = p_holm < alpha',
      ticket_clauses: 'clauses de la source en vigueur dont l entree est la periode (nouvelles ou remplacantes)',
      slope: 'moindres carres de ln(jetons / clauses du ticket) sur la periode ; IC a 95 % par t(0,975 ; n-2)',
    },
    cells: cellsOut,
    E1: { ...e1, p_holm: h1 ?? null, reject: decide(h1) },
    E2: { ...e2, p_holm: h2 ?? null, reject: decide(h2) },
    experience1: { source: experience1.source, values: experience1.values, mean: experience1.mean, sd: experience1.sd },
  }
}
