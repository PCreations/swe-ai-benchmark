// Display formats of the reference UI (written here independently of
// packages/ui-oracle/src/formats.ts, which reads them back).
import type { Formats, ResultField } from './map'

const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']
const SYMBOLS: Record<string, string> = { EUR: '€', USD: '$', GBP: '£' }

function decimal(n: number, decimals: number, grouped: boolean): string {
  const abs = Math.abs(n)
  const scale = 10 ** decimals
  let int = String(Math.floor(abs / scale))
  if (grouped) int = int.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  const frac = decimals > 0 ? '.' + String(abs % scale).padStart(decimals, '0') : ''
  return (n < 0 ? '-' : '') + int + frac
}

function instant(v: string, f: Formats): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(Z|([+-])(\d{2}):(\d{2}))$/.exec(v)
  if (!m) return v
  const [y, mo, d, h] = [Number(m[1]), Number(m[2]), Number(m[3]), Number(m[4])]
  if (mo < 1 || mo > 12 || h > 23) return v
  let zone = 'UTC'
  if (m[7] !== 'Z' && !(m[9] === '00' && m[10] === '00')) zone = `UTC${m[8]}${Number(m[9])}${m[10] === '00' ? '' : ':' + m[10]}`
  if (f.instant === 'iso') return `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}:${m[6]} ${zone}`
  const clock = `${h % 12 === 0 ? 12 : h % 12}:${m[5]}:${m[6]} ${h < 12 ? 'AM' : 'PM'}`
  if (f.instant === 'short') return `${m[2]}/${m[3]}/${m[1]}, ${clock} ${zone}`
  const weekday = WEEKDAYS[new Date(Date.UTC(y, mo - 1, d)).getUTCDay()]
  return `${weekday}, ${MONTHS[mo - 1]} ${d}, ${y} at ${clock} ${zone}`
}

function date(v: string, f: Formats): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(v)
  if (!m || Number(m[2]) < 1 || Number(m[2]) > 12) return v
  if (f.instant === 'long') return `${MONTHS[Number(m[2]) - 1]} ${Number(m[3])}, ${Number(m[1])}`
  if (f.instant === 'short') return `${m[2]}/${m[3]}/${m[1]}`
  return v
}

function month(v: string, f: Formats): string {
  const m = /^(\d{4})-(\d{2})$/.exec(v)
  if (!m || Number(m[2]) < 1 || Number(m[2]) > 12) return v
  if (f.instant === 'long') return `${MONTHS[Number(m[2]) - 1]} ${m[1]}`
  if (f.instant === 'short') return `${m[2]}/${m[1]}`
  return v
}

function percent(bp: number, f: Formats): string {
  if (f.percent === 'fixed') return `${decimal(bp, 2, true)}%`
  const frac = String(Math.abs(bp) % 100).padStart(2, '0').replace(/0+$/, '')
  return `${bp < 0 ? '-' : ''}${decimal(Math.trunc(Math.abs(bp) / 100), 0, true)}${frac ? '.' + frac : ''}%`
}

export function read(object: unknown, path: string): unknown {
  if (path === '') return object
  let v: unknown = object
  for (const k of path.split('.')) {
    if (v === null || typeof v !== 'object') return undefined
    v = (v as Record<string, unknown>)[k]
  }
  return v
}

export interface Rendering {
  formats: Formats
  enums: Record<string, Record<string, string>>
  defects: string[]
}

/** Text shown for a field value; `owner` is the object that carries the field (sibling currency). */
export function display(v: unknown, field: ResultField, owner: unknown, r: Rendering): string {
  const f = r.formats
  if (v === undefined) return ''
  if (v === null) return f.nullText
  const fmt = field.format
  if (fmt.startsWith('list:')) return Array.isArray(v) ? (v.length === 0 ? f.emptyList : v.join(', ')) : String(v)
  if (fmt.startsWith('enum:')) return typeof v === 'string' ? (r.enums[fmt.slice(5)]?.[v] ?? v) : String(v)
  const int = typeof v === 'number' && Number.isInteger(v)
  switch (fmt) {
    case 'boolean':
      return v === true ? f.boolean[0] : v === false ? f.boolean[1] : String(v)
    case 'money': {
      if (!int) return String(v)
      const sibling = field.currencyFrom ? read(owner, field.currencyFrom) : undefined
      const currency = typeof sibling === 'string' ? sibling : (field.currency ?? 'EUR')
      const cents = v as number
      if (r.defects.includes('wrong-money-format')) return `${(cents / 100).toFixed(1)} ${currency}`
      const number = decimal(Math.abs(cents), 2, true)
      const sign = cents < 0 ? '-' : ''
      if (f.money === 'code') return `${sign}${number} ${currency}`
      return SYMBOLS[currency] ? `${sign}${SYMBOLS[currency]}${number}` : `${sign}${currency} ${number}`
    }
    case 'rate':
      return int ? decimal(v as number, 6, false) : String(v)
    case 'percent':
      return int ? percent(v as number, f) : String(v)
    case 'instant':
    case 'local_instant':
      return typeof v === 'string' ? instant(v, f) : String(v)
    case 'date':
      return typeof v === 'string' ? date(v, f) : String(v)
    case 'month':
      return typeof v === 'string' ? month(v, f) : String(v)
    default:
      return String(v)
  }
}

/** Argument value typed in a field; `undefined`: empty field; `null`: input not valid. */
export function typed(text: string, type: string): unknown {
  if (text === '') return undefined
  if (type === 'integer') return /^-?\d+$/.test(text) ? Number(text) : null
  if (type === 'money' || type === 'rate') {
    const dec = type === 'money' ? 2 : 6
    const m = new RegExp(`^(-)?(\\d+)\\.(\\d{${dec}})$`).exec(text)
    if (!m) return null
    const n = Number(m[2]) * 10 ** dec + Number(m[3])
    return m[1] ? -n : n
  }
  return text
}
