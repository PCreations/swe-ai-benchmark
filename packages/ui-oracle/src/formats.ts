// ─────────────────────────────────────────────────────────────────────────────
// @bench/ui-oracle — FORMATS D'AFFICHAGE, dans les deux sens.
//
// `formatValue` écrit la valeur de la réponse comme l'interface doit
// l'afficher ; `parseValue` relit un texte affiché et rend la valeur de la
// réponse, ou échoue si le texte n'a pas la forme fixée. Chaque format est
// INVERSIBLE : parse(format(v)) = v pour toute valeur que le modèle produit.
// Le pilote relit l'écran avec `parseValue` ; le document cite des exemples
// produits par `formatValue`.
// ─────────────────────────────────────────────────────────────────────────────
import type { UiFormat, UiFormats, UiMap } from './ui-map.js'

export const JOURS = ['dimanche', 'lundi', 'mardi', 'mercredi', 'jeudi', 'vendredi', 'samedi'] as const
export const MOIS = ['janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août', 'septembre', 'octobre', 'novembre', 'décembre'] as const
export const SYMBOLES: Readonly<Record<string, string>> = { EUR: '€', USD: '$US', GBP: '£GB' }

const NBSP = ' '
const NNBSP = ' '
const p2 = (n: number): string => String(n).padStart(2, '0')

/** Espaces de toute sorte ramenées à une espace simple, bords coupés. */
export function normalizeText(s: string): string {
  return s.replace(/[\s   ]+/gu, ' ').trim()
}

interface Wall {
  readonly y: number
  readonly mo: number
  readonly d: number
  readonly h: number
  readonly mi: number
  readonly s: number
  /** Suffixe de fuseau affiché : 'UTC', 'UTC+2', 'UTC-3:30'. */
  readonly zone: string
}

const RE_UTC = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})Z$/u
const RE_LOCAL = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})([+-])(\d{2}):(\d{2})$/u

function zoneLabel(sign: string, hh: string, mm: string): string {
  if (hh === '00' && mm === '00') return 'UTC'
  return `UTC${sign}${String(Number(hh))}${mm === '00' ? '' : `:${mm}`}`
}

function wallOf(v: string, local: boolean): Wall | null {
  const m = (local ? RE_LOCAL : RE_UTC).exec(v)
  if (m === null) return null
  const n = (i: number): number => Number(m[i])
  return { y: n(1), mo: n(2), d: n(3), h: n(4), mi: n(5), s: n(6), zone: local ? zoneLabel(m[7] as string, m[8] as string, m[9] as string) : 'UTC' }
}

const weekday = (y: number, mo: number, d: number): string => JOURS[new Date(Date.UTC(y, mo - 1, d)).getUTCDay()] as string
const dayLong = (d: number): string => (d === 1 ? '1er' : String(d))

function formatInstant(v: string, local: boolean, f: UiFormats): string {
  const w = wallOf(v, local)
  if (w === null) return v
  const heure = `${p2(w.h)}:${p2(w.mi)}:${p2(w.s)}`
  if (f.instant === 'long') return `${weekday(w.y, w.mo, w.d)} ${dayLong(w.d)} ${MOIS[w.mo - 1] as string} ${String(w.y)} à ${heure} ${w.zone}`
  if (f.instant === 'court') return `${p2(w.d)}/${p2(w.mo)}/${String(w.y)} ${heure} ${w.zone}`
  return `${String(w.y)}-${p2(w.mo)}-${p2(w.d)} ${heure} ${w.zone}`
}

function zoneBack(z: string): string | null {
  if (z === 'UTC') return '+00:00'
  const m = /^UTC([+-])(\d{1,2})(?::(\d{2}))?$/u.exec(z)
  if (m === null) return null
  return `${m[1] as string}${p2(Number(m[2]))}:${m[3] ?? '00'}`
}

function parseInstant(t: string, local: boolean, f: UiFormats): string | null {
  let y: number, mo: number, d: number, heure: string, zone: string
  if (f.instant === 'long') {
    const m = /^(\p{L}+) (\d{1,2})(er)? (\p{L}+) (\d{4}) à (\d{2}:\d{2}:\d{2}) (UTC(?:[+-]\d{1,2}(?::\d{2})?)?)$/u.exec(t)
    if (m === null) return null
    mo = MOIS.indexOf(m[4] as (typeof MOIS)[number]) + 1
    if (mo === 0) return null
    y = Number(m[5])
    d = Number(m[2])
    if ((d === 1) !== (m[3] === 'er')) return null
    if (weekday(y, mo, d) !== m[1]) return null
    heure = m[6] as string
    zone = m[7] as string
  } else if (f.instant === 'court') {
    const m = /^(\d{2})\/(\d{2})\/(\d{4}) (\d{2}:\d{2}:\d{2}) (UTC(?:[+-]\d{1,2}(?::\d{2})?)?)$/u.exec(t)
    if (m === null) return null
    d = Number(m[1])
    mo = Number(m[2])
    y = Number(m[3])
    heure = m[4] as string
    zone = m[5] as string
  } else {
    const m = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}:\d{2}:\d{2}) (UTC(?:[+-]\d{1,2}(?::\d{2})?)?)$/u.exec(t)
    if (m === null) return null
    y = Number(m[1])
    mo = Number(m[2])
    d = Number(m[3])
    heure = m[4] as string
    zone = m[5] as string
  }
  const base = `${String(y).padStart(4, '0')}-${p2(mo)}-${p2(d)}T${heure}`
  if (!local) return zone === 'UTC' ? `${base}Z` : null
  const z = zoneBack(zone)
  return z === null ? null : `${base}${z}`
}

function formatDate(v: string, f: UiFormats): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/u.exec(v)
  if (m === null) return v
  const [y, mo, d] = [Number(m[1]), Number(m[2]), Number(m[3])]
  if (mo < 1 || mo > 12) return v
  if (f.instant === 'long') return `${dayLong(d)} ${MOIS[mo - 1] as string} ${String(y)}`
  if (f.instant === 'court') return `${p2(d)}/${p2(mo)}/${String(y)}`
  return v
}

function parseDate(t: string, f: UiFormats): string | null {
  if (f.instant === 'long') {
    const m = /^(\d{1,2})(er)? (\p{L}+) (\d{4})$/u.exec(t)
    if (m === null) return null
    const mo = MOIS.indexOf(m[3] as (typeof MOIS)[number]) + 1
    const d = Number(m[1])
    if (mo === 0 || (d === 1) !== (m[2] === 'er')) return null
    return `${m[4] as string}-${p2(mo)}-${p2(d)}`
  }
  if (f.instant === 'court') {
    const m = /^(\d{2})\/(\d{2})\/(\d{4})$/u.exec(t)
    return m === null ? null : `${m[3] as string}-${m[2] as string}-${m[1] as string}`
  }
  return /^\d{4}-\d{2}-\d{2}$/u.test(t) ? t : null
}

function formatMonth(v: string, f: UiFormats): string {
  const m = /^(\d{4})-(\d{2})$/u.exec(v)
  if (m === null) return v
  const mo = Number(m[2])
  if (mo < 1 || mo > 12) return v
  if (f.instant === 'long') return `${MOIS[mo - 1] as string} ${m[1] as string}`
  if (f.instant === 'court') return `${m[2] as string}/${m[1] as string}`
  return v
}

function parseMonth(t: string, f: UiFormats): string | null {
  if (f.instant === 'long') {
    const m = /^(\p{L}+) (\d{4})$/u.exec(t)
    if (m === null) return null
    const mo = MOIS.indexOf(m[1] as (typeof MOIS)[number]) + 1
    return mo === 0 ? null : `${m[2] as string}-${p2(mo)}`
  }
  if (f.instant === 'court') {
    const m = /^(\d{2})\/(\d{4})$/u.exec(t)
    return m === null ? null : `${m[2] as string}-${m[1] as string}`
  }
  return /^\d{4}-\d{2}$/u.test(t) ? t : null
}

/** Écriture décimale française d'un entier divisé par 10^dec : groupes de trois, virgule. */
export function decimalFr(n: number, dec: number, group: boolean): string {
  const neg = n < 0
  const abs = Math.abs(n)
  const scale = 10 ** dec
  const ent = Math.floor(abs / scale)
  const frac = abs % scale
  let e = String(ent)
  if (group) e = e.replace(/\B(?=(\d{3})+(?!\d))/gu, NNBSP)
  return `${neg ? '-' : ''}${e}${dec > 0 ? `,${String(frac).padStart(dec, '0')}` : ''}`
}

function parseDecimalFr(t: string, dec: number): number | null {
  const m = new RegExp(`^(-)?(\\d{1,3}(?: \\d{3})*|\\d+)${dec > 0 ? `,(\\d{${String(dec)}})` : ''}$`, 'u').exec(t)
  if (m === null) return null
  const ent = Number((m[2] as string).replace(/ /gu, ''))
  const v = ent * 10 ** dec + (dec > 0 ? Number(m[3]) : 0)
  return m[1] === '-' ? -v : v
}

export function formatMoney(cents: number, currency: string, f: UiFormats): string {
  const nombre = decimalFr(cents, 2, true)
  return f.montant === 'symbole' ? `${nombre}${NBSP}${SYMBOLES[currency] ?? currency}` : `${nombre}${NBSP}${currency}`
}

function parseMoney(t: string, f: UiFormats): { cents: number; currency: string } | null {
  const i = t.lastIndexOf(' ')
  if (i < 0) return null
  const cents = parseDecimalFr(t.slice(0, i), 2)
  if (cents === null) return null
  const unit = t.slice(i + 1)
  if (f.montant === 'symbole') {
    const code = Object.entries(SYMBOLES).find(([, s]) => s === unit)?.[0]
    if (code !== undefined) return { cents, currency: code }
    return /^[A-Z]{3}$/u.test(unit) && SYMBOLES[unit] === undefined ? { cents, currency: unit } : null
  }
  return /^[A-Z]{3}$/u.test(unit) ? { cents, currency: unit } : null
}

function formatPercent(bp: number, f: UiFormats): string {
  if (f.pourcent === 'fixe') return `${decimalFr(bp, 2, true)}${NBSP}%`
  const frac = String(Math.abs(bp) % 100).padStart(2, '0').replace(/0+$/u, '')
  const ent = decimalFr(Math.trunc(Math.abs(bp) / 100), 0, true)
  return `${bp < 0 ? '-' : ''}${ent}${frac === '' ? '' : `,${frac}`}${NBSP}%`
}

function parsePercent(t: string, f: UiFormats): number | null {
  if (!t.endsWith(' %')) return null
  const n = t.slice(0, -2)
  if (f.pourcent === 'fixe') return parseDecimalFr(n, 2)
  const m = /^(-?[\d ]+)(?:,(\d{1,2}))?$/u.exec(n)
  if (m === null) return null
  if (m[2] !== undefined && m[2].endsWith('0')) return null
  return parseDecimalFr(`${m[1] as string},${(m[2] ?? '').padEnd(2, '0')}`, 2)
}

export interface FormatContext {
  readonly formats: UiFormats
  readonly enums: UiMap['enums']
  /** `montant` : la devise à afficher. */
  readonly currency?: string
}

/** Le texte qu'affiche l'interface pour une valeur de la réponse. */
export function formatValue(v: unknown, format: UiFormat, ctx: FormatContext): string {
  const f = ctx.formats
  if (v === null) return f.nul
  if (format.startsWith('liste:')) {
    if (!Array.isArray(v)) return String(v)
    return v.length === 0 ? f.vide : v.map((x) => String(x)).join(', ')
  }
  if (format.startsWith('enum:')) {
    const t = ctx.enums[format.slice(5)] ?? {}
    return typeof v === 'string' ? (t[v] ?? v) : String(v)
  }
  switch (format) {
    case 'booleen':
      return v === true ? f.booleen[0] : v === false ? f.booleen[1] : String(v)
    case 'montant':
      return typeof v === 'number' && Number.isInteger(v) ? formatMoney(v, ctx.currency ?? 'EUR', f) : String(v)
    case 'taux':
      return typeof v === 'number' && Number.isInteger(v) ? decimalFr(v, 6, false) : String(v)
    case 'pourcent':
      return typeof v === 'number' && Number.isInteger(v) ? formatPercent(v, f) : String(v)
    case 'instant':
      return typeof v === 'string' ? formatInstant(v, false, f) : String(v)
    case 'instant_local':
      return typeof v === 'string' ? formatInstant(v, true, f) : String(v)
    case 'date':
      return typeof v === 'string' ? formatDate(v, f) : String(v)
    case 'mois':
      return typeof v === 'string' ? formatMonth(v, f) : String(v)
    default:
      return String(v)
  }
}

export type Parsed = { readonly ok: true; readonly value: unknown; readonly currency?: string } | { readonly ok: false }

/** La valeur de la réponse qu'un texte affiché représente ; `ok: false` si le texte n'a pas la forme du format. */
export function parseValue(texte: string, format: UiFormat, ctx: FormatContext): Parsed {
  const f = ctx.formats
  const t = normalizeText(texte)
  if (t === normalizeText(f.nul)) return { ok: true, value: null }
  if (format.startsWith('liste:')) {
    if (t === normalizeText(f.vide)) return { ok: true, value: [] }
    const parts = t.split(', ')
    if (format === 'liste:entier') {
      if (!parts.every((x) => /^-?\d+$/u.test(x))) return { ok: false }
      return { ok: true, value: parts.map(Number) }
    }
    return { ok: true, value: parts }
  }
  if (format.startsWith('enum:')) {
    const table = ctx.enums[format.slice(5)] ?? {}
    const hit = Object.entries(table).find(([, l]) => normalizeText(l) === t)
    return { ok: true, value: hit !== undefined ? hit[0] : t }
  }
  const str = (s: string | null): Parsed => (s === null ? { ok: false } : { ok: true, value: s })
  const num = (n: number | null): Parsed => (n === null ? { ok: false } : { ok: true, value: n })
  switch (format) {
    case 'entier':
      return /^-?\d+$/u.test(t) ? { ok: true, value: Number(t) } : { ok: false }
    case 'booleen':
      return t === f.booleen[0] ? { ok: true, value: true } : t === f.booleen[1] ? { ok: true, value: false } : { ok: false }
    case 'montant': {
      const m = parseMoney(t, f)
      return m === null ? { ok: false } : { ok: true, value: m.cents, currency: m.currency }
    }
    case 'taux':
      return num(parseDecimalFr(t, 6))
    case 'pourcent':
      return num(parsePercent(t, f))
    case 'instant':
      return str(parseInstant(t, false, f))
    case 'instant_local':
      return str(parseInstant(t, true, f))
    case 'date':
      return str(parseDate(t, f))
    case 'mois':
      return str(parseMonth(t, f))
    default:
      return { ok: true, value: t }
  }
}

/** Ce que l'utilisateur tape dans un champ de formulaire pour une valeur d'argument. */
export function inputText(v: unknown, type: 'texte' | 'entier' | 'choix' | 'montant' | 'taux'): string | null {
  if (v === undefined) return ''
  switch (type) {
    case 'texte':
    case 'choix':
      return typeof v === 'string' ? v : null
    case 'entier':
      return typeof v === 'number' && Number.isInteger(v) ? String(v) : null
    case 'montant':
      return typeof v === 'number' && Number.isInteger(v) ? decimalFr(v, 2, false) : null
    case 'taux':
      return typeof v === 'number' && Number.isInteger(v) ? decimalFr(v, 6, false) : null
  }
}
