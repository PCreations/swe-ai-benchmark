// Formats d'affichage de l'interface de référence (écrits ici indépendamment
// de packages/ui-oracle/src/formats.ts, qui les relit).
import type { ChampResultat, Formats } from './carte'

const JOURS = ['dimanche', 'lundi', 'mardi', 'mercredi', 'jeudi', 'vendredi', 'samedi']
const MOIS = ['janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août', 'septembre', 'octobre', 'novembre', 'décembre']
const SYMBOLES: Record<string, string> = { EUR: '€', USD: '$US', GBP: '£GB' }
const deux = (n: number | string) => String(n).padStart(2, '0')

function nombre(n: number, decimales: number, groupes: boolean): string {
  const abs = Math.abs(n)
  const echelle = 10 ** decimales
  let entier = String(Math.floor(abs / echelle))
  if (groupes) entier = entier.replace(/\B(?=(\d{3})+(?!\d))/g, ' ')
  const frac = decimales > 0 ? ',' + String(abs % echelle).padStart(decimales, '0') : ''
  return (n < 0 ? '-' : '') + entier + frac
}

function instant(v: string, f: Formats): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(Z|([+-])(\d{2}):(\d{2}))$/.exec(v)
  if (!m) return v
  let zone = 'UTC'
  if (m[7] !== 'Z' && !(m[9] === '00' && m[10] === '00')) zone = `UTC${m[8]}${Number(m[9])}${m[10] === '00' ? '' : ':' + m[10]}`
  const heure = `${m[4]}:${m[5]}:${m[6]}`
  const [a, mo, j] = [Number(m[1]), Number(m[2]), Number(m[3])]
  if (f.instant === 'long') {
    const jour = JOURS[new Date(Date.UTC(a, mo - 1, j)).getUTCDay()]
    return `${jour} ${j === 1 ? '1er' : j} ${MOIS[mo - 1]} ${a} à ${heure} ${zone}`
  }
  if (f.instant === 'court') return `${m[3]}/${m[2]}/${m[1]} ${heure} ${zone}`
  return `${m[1]}-${m[2]}-${m[3]} ${heure} ${zone}`
}

function date(v: string, f: Formats): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(v)
  if (!m || Number(m[2]) < 1 || Number(m[2]) > 12) return v
  if (f.instant === 'long') return `${Number(m[3]) === 1 ? '1er' : Number(m[3])} ${MOIS[Number(m[2]) - 1]} ${Number(m[1])}`
  if (f.instant === 'court') return `${m[3]}/${m[2]}/${m[1]}`
  return v
}

function mois(v: string, f: Formats): string {
  const m = /^(\d{4})-(\d{2})$/.exec(v)
  if (!m || Number(m[2]) < 1 || Number(m[2]) > 12) return v
  if (f.instant === 'long') return `${MOIS[Number(m[2]) - 1]} ${m[1]}`
  if (f.instant === 'court') return `${m[2]}/${m[1]}`
  return v
}

function pourcent(bp: number, f: Formats): string {
  if (f.pourcent === 'fixe') return `${nombre(bp, 2, true)} %`
  const frac = String(Math.abs(bp) % 100).padStart(2, '0').replace(/0+$/, '')
  return `${bp < 0 ? '-' : ''}${nombre(Math.trunc(Math.abs(bp) / 100), 0, true)}${frac ? ',' + frac : ''} %`
}

export function lire(objet: unknown, chemin: string): unknown {
  if (chemin === '') return objet
  let v: unknown = objet
  for (const k of chemin.split('.')) {
    if (v === null || typeof v !== 'object') return undefined
    v = (v as Record<string, unknown>)[k]
  }
  return v
}

export interface Rendu {
  formats: Formats
  enums: Record<string, Record<string, string>>
  defauts: string[]
}

/** Texte affiché pour la valeur d'un champ ; `objet` est l'objet qui porte le champ (devise voisine). */
export function afficher(v: unknown, champ: ChampResultat, objet: unknown, r: Rendu): string {
  const f = r.formats
  if (v === undefined) return ''
  if (v === null) return f.nul
  const fmt = champ.format
  if (fmt.startsWith('liste:')) return Array.isArray(v) ? (v.length === 0 ? f.vide : v.join(', ')) : String(v)
  if (fmt.startsWith('enum:')) return typeof v === 'string' ? (r.enums[fmt.slice(5)]?.[v] ?? v) : String(v)
  const entier = typeof v === 'number' && Number.isInteger(v)
  switch (fmt) {
    case 'booleen':
      return v === true ? f.booleen[0] : v === false ? f.booleen[1] : String(v)
    case 'montant': {
      if (!entier) return String(v)
      const voisine = champ.currencyFrom ? lire(objet, champ.currencyFrom) : undefined
      const devise = typeof voisine === 'string' ? voisine : (champ.currency ?? 'EUR')
      if (r.defauts.includes('montant-faux')) return `${((v as number) / 100).toFixed(2)} ${devise}`
      return `${nombre(v as number, 2, true)} ${f.montant === 'symbole' ? (SYMBOLES[devise] ?? devise) : devise}`
    }
    case 'taux':
      return entier ? nombre(v as number, 6, false) : String(v)
    case 'pourcent':
      return entier ? pourcent(v as number, f) : String(v)
    case 'instant':
    case 'instant_local':
      return typeof v === 'string' ? instant(v, f) : String(v)
    case 'date':
      return typeof v === 'string' ? date(v, f) : String(v)
    case 'mois':
      return typeof v === 'string' ? mois(v, f) : String(v)
    default:
      return String(v)
  }
}

/** Valeur d'argument saisie dans un champ ; `undefined` : champ vide ; `null` : saisie non valable. */
export function saisie(texte: string, type: string): unknown {
  if (texte === '') return undefined
  if (type === 'entier') return /^-?\d+$/.test(texte) ? Number(texte) : null
  if (type === 'montant' || type === 'taux') {
    const dec = type === 'montant' ? 2 : 6
    const m = new RegExp(`^(-)?(\\d+),(\\d{${dec}})$`).exec(texte)
    if (!m) return null
    const n = Number(m[2]) * 10 ** dec + Number(m[3])
    return m[1] ? -n : n
  }
  return texte
}
