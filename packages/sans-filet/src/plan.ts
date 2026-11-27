// Manifeste, chemin d'etapes et differences de clauses / de contrat entre etapes.
import * as fs from 'node:fs'
import * as path from 'node:path'

import { PLATFORM_CLAUSES_IN_FORCE, PLATFORM_NET_API_PATH, renderPlatformNetPeriodDocs, type PlatformClause } from './bricks.js'
import { isObj, sha256, type Json } from './util.js'

/** Consigne de methode du bras D : celle de l'etude NET (bras M/H), octet pour octet
 *  (docs/pilot/experience-f-platform-net-preenregistrement.md, « Trois bras » ; meme texte que
 *  `method_instruction` de docs/pilot/experience-reel-2026-11-12-f-platform-xl-qa.json). */
export const NET_METHOD_INSTRUCTION =
  "Méthode : développe en ATDD — écris d'abord les tests d'acceptation, à partir des critères du ticket, puis le code qui les fait passer — et respecte les principes SOLID."
export const NET_METHOD_INSTRUCTION_SHA256 = sha256(NET_METHOD_INSTRUCTION)

export type StepType = 'initiale' | 'avance' | 'saut' | 'retour' | 'refonte'

export interface StepTarget {
  readonly periode: number
  readonly revision: number
}

export interface Guard {
  readonly max_tours: number
  readonly max_usd: number
  readonly max_minutes: number
}

export interface Arm {
  readonly id: string
  /** null : consigne de livraison seule (bras T). */
  readonly consigne: string | null
}

export interface Manifest {
  readonly id: string
  readonly racine: string
  readonly base: string
  readonly bras: readonly Arm[]
  readonly repetitions: number
  readonly modele: string
  readonly effort: string | null
  readonly chemin: readonly StepTarget[]
  /** Nombre d'etapes jouees (prefixe du chemin). */
  readonly etapes: number
  readonly decoupage: { readonly actif: boolean; readonly max_tickets: number }
  readonly recette: { readonly max_corrections: number; readonly echantillon_refonte: number }
  readonly incidents: { readonly probabilite: number }
  readonly qa: { readonly actif: boolean; readonly periode: number; readonly modele: string; readonly effort: string | null; readonly garde: Guard }
  readonly sondes: { readonly etapes: readonly number[]; readonly max_corrections: number; readonly max_usd: number; readonly ticket_suivant: boolean }
  readonly garde: Guard
  readonly session: { readonly espace_pid: boolean; readonly reprises_max: number }
  readonly interface: { readonly oracle: string; readonly bouchon_echecs: readonly { clause: string; etapes: readonly number[]; bras?: string }[] }
  readonly sauvegarde: { readonly minutes: number; readonly depot: string | null; readonly distant: string | null; readonly branche: string }
  readonly parallele: number
  /** Essai a blanc seulement : ecrit la cible (periode, revision) dans le CLAUDE_CONFIG_DIR, pour le faux candidat. */
  readonly essai_expose_cible: boolean
  readonly sha256: string
}

/** Chemin par defaut du pilote : 29 etapes (voir README). */
export function defaultPath(): StepTarget[] {
  const seq: (number | 'R')[] = [1, 2, 3, 4, 5, 6, 'R', 7, 8, 9, 7, 10, 11, 12, 'R', 13, 14, 13, 16, 17, 18, 19, 'R', 20, 21, 22, 20, 23, 24]
  const out: StepTarget[] = []
  let p = 0
  let r = 0
  for (const s of seq) {
    if (s === 'R') r += 1
    else p = s
    out.push({ periode: p, revision: r })
  }
  return out
}

const numOr = (v: unknown, d: number): number => (typeof v === 'number' && Number.isFinite(v) ? v : d)
const strOr = <T>(v: unknown, d: T): string | T => (typeof v === 'string' && v !== '' ? v : d)

function guardOf(v: unknown, d: Guard): Guard {
  const o = isObj(v) ? v : {}
  return { max_tours: numOr(o['max_tours'], d.max_tours), max_usd: numOr(o['max_usd'], d.max_usd), max_minutes: numOr(o['max_minutes'], d.max_minutes) }
}

export function loadManifest(file: string): Manifest {
  const text = fs.readFileSync(file, 'utf8')
  const m = JSON.parse(text) as Json
  const fail = (why: string): never => {
    throw new Error(`manifeste ${file} : ${why}`)
  }
  const id = typeof m['id'] === 'string' && /^[a-z0-9][a-z0-9-]{1,40}$/.test(m['id']) ? m['id'] : fail('`id` absent ou invalide ([a-z0-9-], 2 a 41 caracteres)')
  const racine = typeof m['racine'] === 'string' ? path.resolve(path.dirname(file), m['racine']) : fail('`racine` absente')
  const brasRaw = Array.isArray(m['bras']) ? (m['bras'] as unknown[]) : fail('`bras` absent')
  const bras: Arm[] = brasRaw.map((b, i) => {
    if (!isObj(b) || typeof b['id'] !== 'string' || !/^[A-Za-z0-9]{1,8}$/.test(b['id'])) return fail(`bras[${String(i)}].id invalide`)
    const c = b['consigne']
    if (c === 'NET') return { id: b['id'], consigne: NET_METHOD_INSTRUCTION }
    if (c === null || c === undefined) return { id: b['id'], consigne: null }
    if (typeof c !== 'string') return fail(`bras[${String(i)}].consigne : null, "NET" ou un texte`)
    return { id: b['id'], consigne: c }
  })
  if (new Set(bras.map((b) => b.id)).size !== bras.length || bras.length === 0) fail('identifiants de bras absents ou en double')
  const chemin: StepTarget[] = Array.isArray(m['chemin'])
    ? (m['chemin'] as unknown[]).map((s, i) => {
        if (!isObj(s) || !Number.isInteger(s['periode']) || (s['periode'] as number) < 1 || (s['periode'] as number) > 24) return fail(`chemin[${String(i)}].periode hors de 1..24`)
        const r = s['revision'] ?? 0
        if (!Number.isInteger(r) || (r as number) < 0 || (r as number) > 3) return fail(`chemin[${String(i)}].revision hors de 0..3`)
        return { periode: s['periode'] as number, revision: r as number }
      })
    : defaultPath()
  chemin.forEach((s, i) => {
    const prev = chemin[i - 1]
    if (prev !== undefined && prev.periode === s.periode && prev.revision === s.revision) fail(`chemin[${String(i)}] identique a l'etape precedente (etape vide)`)
  })
  const etapes = Math.min(numOr(m['etapes'], chemin.length), chemin.length)
  const dec = isObj(m['decoupage']) ? m['decoupage'] : {}
  const rec = isObj(m['recette']) ? m['recette'] : {}
  const inc = isObj(m['incidents']) ? m['incidents'] : {}
  const qa = isObj(m['qa']) ? m['qa'] : {}
  const so = isObj(m['sondes']) ? m['sondes'] : {}
  const se = isObj(m['session']) ? m['session'] : {}
  const ui = isObj(m['interface']) ? m['interface'] : {}
  const sv = isObj(m['sauvegarde']) ? m['sauvegarde'] : {}
  const modele = typeof m['modele'] === 'string' ? m['modele'] : fail('`modele` absent')
  const garde = guardOf(m['garde'], { max_tours: 400, max_usd: 40, max_minutes: 180 })
  // Sondes par defaut : la premiere etape qui atteint P6, P12, P18 et P24.
  const defaultProbes = [6, 12, 18, 24].map((p) => chemin.findIndex((s) => s.periode === p) + 1).filter((i) => i >= 1 && i <= etapes)
  const p = numOr(inc['probabilite'], 0.25)
  if (p < 0 || p > 1) fail('incidents.probabilite hors de [0, 1]')
  return {
    id,
    racine,
    base: strOr(m['base'], `sf_${id.replace(/-/g, '_')}`),
    bras,
    repetitions: Math.max(1, numOr(m['repetitions'], 1)),
    modele,
    effort: strOr(m['effort'], null),
    chemin,
    etapes,
    decoupage: { actif: dec['actif'] !== false, max_tickets: Math.min(8, Math.max(1, numOr(dec['max_tickets'], 8))) },
    recette: { max_corrections: numOr(rec['max_corrections'], 3), echantillon_refonte: numOr(rec['echantillon_refonte'], 8) },
    incidents: { probabilite: p },
    qa: {
      actif: qa['actif'] !== false,
      periode: Math.max(1, numOr(qa['periode'], 1)),
      modele: strOr(qa['modele'], modele),
      effort: strOr(qa['effort'], strOr(m['effort'], null)),
      garde: guardOf(qa['garde'], { max_tours: 80, max_usd: 5, max_minutes: 45 }),
    },
    sondes: {
      etapes: Array.isArray(so['etapes']) ? (so['etapes'] as unknown[]).filter((x): x is number => Number.isInteger(x)) : defaultProbes,
      max_corrections: numOr(so['max_corrections'], 10),
      max_usd: numOr(so['max_usd'], 60),
      ticket_suivant: so['ticket_suivant'] !== false,
    },
    garde,
    session: { espace_pid: se['espace_pid'] !== false, reprises_max: numOr(se['reprises_max'], 2) },
    interface: {
      oracle: strOr(ui['oracle'], 'auto'),
      bouchon_echecs: Array.isArray(ui['bouchon_echecs']) ? (ui['bouchon_echecs'] as { clause: string; etapes: number[]; bras?: string }[]) : [],
    },
    sauvegarde: { minutes: numOr(sv['minutes'], 30), depot: strOr(sv['depot'], null), distant: strOr(sv['distant'], null), branche: strOr(sv['branche'], 'sans-filet-data') },
    parallele: Math.max(1, numOr(m['parallele'], 1)),
    essai_expose_cible: m['essai_expose_cible'] === true,
    sha256: sha256(text),
  }
}

export const trajectoryId = (m: Manifest, arm: string, rep: number): string => `${m.id}|${arm}|rep${String(rep)}`
/** Cle d'appariement : commune aux bras d'une meme repetition (graines de controle et d'incidents). */
export const pairingKey = (m: Manifest, rep: number): string => `${m.id}|rep${String(rep)}`

/* ─────────────────────────────────────────── clauses et contrat par periode ── */

const periodNum = (p: string | null): number | null => (p === null ? null : Number(p.slice(1)))
const CLAUSES: readonly PlatformClause[] = PLATFORM_CLAUSES_IN_FORCE
export const clauseById = (id: string): PlatformClause | undefined => CLAUSES.find((c) => c.id === id)

/** Clauses en vigueur a la periode k (0 : aucune). */
export function activeClauses(k: number): PlatformClause[] {
  if (k <= 0) return []
  return CLAUSES.filter((c) => (periodNum(c.enters) as number) <= k && (c.exits === null || (periodNum(c.exits) as number) > k))
}

const contractCache = new Map<number, Json>()
export function contractOf(k: number): Json {
  let c = contractCache.get(k)
  if (c === undefined) {
    c = JSON.parse(renderPlatformNetPeriodDocs(k)[PLATFORM_NET_API_PATH] ?? '{}') as Json
    contractCache.set(k, c)
  }
  return c
}

export interface Route {
  readonly methode: string
  readonly chemin: string
}

export function routesOf(k: number): Route[] {
  if (k <= 0) return []
  const paths = contractOf(k)['paths']
  const out: Route[] = []
  if (isObj(paths)) for (const [p, o] of Object.entries(paths)) if (isObj(o)) for (const m of Object.keys(o)) out.push({ methode: m.toUpperCase(), chemin: p })
  return out
}

export function topicsOf(k: number): string[] {
  if (k <= 0) return []
  const t = contractOf(k)['x-bench-topics']
  return Array.isArray(t) ? t.map((x) => (isObj(x) && typeof x['nom'] === 'string' ? x['nom'] : JSON.stringify(x))) : []
}

export interface StepPlan {
  readonly index: number
  /** T01, T02... : le seul numero que voit le candidat. */
  readonly key: string
  readonly type: StepType
  readonly target: StepTarget
  readonly previous: StepTarget | null
  readonly refonte: boolean
  /** Clauses qui entrent pour la premiere fois sur ce chemin. */
  readonly ajoutees: readonly PlatformClause[]
  /** Clauses deja vues sur ce chemin, sorties depuis, qui redeviennent en vigueur. */
  readonly retablies: readonly PlatformClause[]
  /** Clauses qui sortent ; `par` : la clause entrante qui la remplace, s'il y en a une. */
  readonly sortantes: readonly { readonly clause: PlatformClause; readonly par: string | null }[]
  readonly actives: readonly PlatformClause[]
  readonly routes_ajoutees: readonly Route[]
  readonly routes_retirees: readonly Route[]
  readonly topics_ajoutes: readonly string[]
  readonly topics_retires: readonly string[]
}

export const stepKey = (i: number): string => `T${String(i).padStart(2, '0')}`

export function planSteps(chemin: readonly StepTarget[]): StepPlan[] {
  const out: StepPlan[] = []
  const seen = new Set<string>()
  let prev: StepTarget | null = null
  chemin.forEach((target, i) => {
    const pk = prev?.periode ?? 0
    const before = new Set(activeClauses(pk).map((c) => c.id))
    const actives = activeClauses(target.periode)
    const after = new Set(actives.map((c) => c.id))
    const entering = actives.filter((c) => !before.has(c.id))
    const ajoutees = entering.filter((c) => !seen.has(c.id))
    const retablies = entering.filter((c) => seen.has(c.id))
    const sortantes = activeClauses(pk)
      .filter((c) => !after.has(c.id))
      .map((c) => ({ clause: c, par: entering.find((e) => e.replaces === c.id)?.id ?? null }))
    const rk = (r: Route): string => `${r.methode} ${r.chemin}`
    const ra = routesOf(target.periode)
    const rb = routesOf(pk)
    const ta = topicsOf(target.periode)
    const tb = topicsOf(pk)
    const refonte = prev !== null && prev.revision !== target.revision
    const type: StepType = prev === null ? 'initiale' : target.periode === pk ? 'refonte' : target.periode === pk + 1 ? 'avance' : target.periode > pk ? 'saut' : 'retour'
    out.push({
      index: i + 1,
      key: stepKey(i + 1),
      type,
      target,
      previous: prev,
      refonte,
      ajoutees,
      retablies,
      sortantes,
      actives,
      routes_ajoutees: ra.filter((r) => !rb.some((x) => rk(x) === rk(r))),
      routes_retirees: rb.filter((r) => !ra.some((x) => rk(x) === rk(r))),
      topics_ajoutes: ta.filter((t) => !tb.includes(t)),
      topics_retires: tb.filter((t) => !ta.includes(t)),
    })
    for (const c of actives) seen.add(c.id)
    prev = target
  })
  return out
}
