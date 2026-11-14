// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — T92 (ADR-027 décision 1) : la référence F-PLATFORM-NET,
// sa source (correspondance opération ↔ route) et les documents de période.
//
//   loadPlatformNetSource(dir)          A1 — lit `dir/correspondance.json`
//                                       (schéma bench.platform-net.correspondance/2,
//                                       révision SC-010 : identifiant dans le
//                                       chemin, forme collection à partir de P24)
//                                       et la REFUSE, en nommant l'opération ou
//                                       la route fautive, si la correspondance
//                                       n'est pas une bijection À CHAQUE
//                                       PÉRIODE P1..P24 entre les opérations
//                                       F-PLATFORM actives (source de clauses,
//                                       `platformActiveOperations`) et les routes
//                                       entrées à cette période ; une forme
//                                       collection compte comme une route pour
//                                       l'unicité (elle est la route de son
//                                       opération, identifiant omis). Les autres
//                                       fichiers de la racine sont facultatifs ;
//                                       présents, les contrats `contracts/Pnn`
//                                       sont lus et confrontés aux routes HTTP
//                                       actives.
//   renderPlatformNetPeriodDocs(n)      A3 — `docs/api.yaml` de la période n :
//                                       le contrat OpenAPI GELÉ de la période
//                                       (contracts/Pnn.openapi.json de la racine
//                                       acceptance/reference-platform-net, lu
//                                       après vérification de son empreinte
//                                       dans MANIFEST.json), écrit en YAML 1.2
//                                       sous sa forme JSON.
//   writePlatformNetPeriodDocs(dir, n)  A3 — écrit ces fichiers dans l'espace du
//                                       candidat, en remplaçant ceux qu'il a
//                                       modifiés, sans toucher aux autres.
//   matchPlatformNetRoute(src, n, …)    la route (ou la forme collection) du
//                                       contrat de la période n que désignent un
//                                       verbe et un chemin concrets, ou null
//                                       (route absente : 404). Partagé par le
//                                       modèle servi (T92) et la porte (T94).
//
// Le service qui sert le modèle attendu par HTTP et par Kafka est dans
// f-platform-net-service.ts (`bench platform-net serve`).
// ─────────────────────────────────────────────────────────────────────────────
import { createHash } from 'node:crypto'
import * as fs from 'node:fs'
import * as path from 'node:path'

import { platformActiveOperations } from '@bench/scenario'

import { benchRootDir } from './f-platform-background.js'

type Json = Record<string, unknown>

export const PLATFORM_NET_CORRESPONDENCE_SCHEMA = 'bench.platform-net.correspondance/2'
/** Statut d'une requête dont le verbe et le chemin ne sont pas une route du contrat de la période (convention route_absente). */
export const PLATFORM_NET_ROUTE_ABSENT_STATUS = 404
/** Racine gelée de F-PLATFORM-NET, relative à la racine du banc. */
export const PLATFORM_NET_FROZEN_ROOT = 'acceptance/reference-platform-net'
/** Contrat OpenAPI de la période dans l'espace du candidat. */
export const PLATFORM_NET_API_PATH = 'docs/api.yaml'
export const PLATFORM_NET_PERIOD_COUNT = 24

const METHODES_HTTP = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']

const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v)
const pnn = (n: number): string => `P${String(n).padStart(2, '0')}`

/** Racine gelée F-PLATFORM-NET (absolue). */
export function platformNetFrozenRootDir(): string {
  return path.join(benchRootDir(), ...PLATFORM_NET_FROZEN_ROOT.split('/'))
}

/* ═══════════════════════════════════════════════════════════ la source */

export interface PlatformNetOperation {
  readonly operation: string
  /** Période d'entrée de la route, 1..24. */
  readonly entre: number
  /** 'VERBE /chemin' ou 'TOPIC <suffixe>'. */
  readonly route: string
  readonly transport: 'http' | 'topic'
  readonly methode?: string
  readonly chemin?: string
  readonly succes?: number
  readonly topicCommande?: string
  readonly topicResultat?: string
  /** Identifiant de ressource du chemin : paramètre du gabarit et nom de l'argument en v1 et en v2 ; null sans identifiant. */
  readonly identifiant: PlatformNetIdentifier | null
  /** Forme collection (route identifiant omis), à partir de sa période d'entrée ; null s'il n'y en a pas. */
  readonly formeCollection: PlatformNetCollectionForm | null
  /** Suffixe du topic d'événement publié après un succès, ou null. */
  readonly evenement: string | null
}

export interface PlatformNetIdentifier {
  readonly parametre: string
  readonly v1: string
  readonly v2: string
}

export interface PlatformNetCollectionForm {
  /** 'VERBE /chemin' de la forme collection. */
  readonly route: string
  readonly chemin: string
  /** Période d'entrée, 1..24. */
  readonly entre: number
}

export interface PlatformNetSource {
  readonly ok: true
  readonly schema: string
  readonly dir: string
  readonly operations: readonly PlatformNetOperation[]
  /** Code HTTP de chaque code d'erreur F-PLATFORM. */
  readonly statuts: Readonly<Record<string, number>>
  readonly conventions: Json
  /** Statut d'une route absente du contrat de la période (404). */
  readonly statutRouteAbsente: number
  /** Contrats OpenAPI par période, quand la source les porte (sinon vide). */
  readonly contrats: ReadonlyMap<number, Json>
}

/** Refus d'une source : `defauts` nomme chaque opération ou route fautive. */
export class PlatformNetSourceError extends Error {
  constructor(
    readonly source: string,
    readonly defauts: readonly string[],
  ) {
    super(`source F-PLATFORM-NET refusée (${source}) : ${String(defauts.length)} défaut(s) : ${defauts.join(' ; ')}`)
    this.name = 'PlatformNetSourceError'
  }
}

/** Périodes en plages lisibles : [1,2,3,7] -> 'P1-P3, P7'. */
function plages(ns: readonly number[]): string {
  const s = [...new Set(ns)].sort((a, b) => a - b)
  const out: string[] = []
  let i = 0
  while (i < s.length) {
    let j = i
    while (j + 1 < s.length && (s[j + 1] as number) === (s[j] as number) + 1) j += 1
    out.push(i === j ? `P${String(s[i])}` : `P${String(s[i])}-P${String(s[j])}`)
    i = j + 1
  }
  return out.join(', ')
}

/** Routes HTTP décrites par un contrat OpenAPI : 'VERBE /chemin' -> operationId. */
function routesDuContrat(doc: Json): Map<string, string> {
  const out = new Map<string, string>()
  if (!estObjet(doc['paths'])) return out
  for (const [chemin, item] of Object.entries(doc['paths'])) {
    if (!estObjet(item)) continue
    for (const m of METHODES_HTTP) {
      const op = item[m.toLowerCase()]
      if (estObjet(op)) out.set(`${m} ${chemin}`, String(op['operationId']))
    }
  }
  return out
}

function lireIdentifiant(v: unknown, nom: string, chemin: string, defauts: string[]): PlatformNetIdentifier | null {
  if (v === undefined || v === null) return null
  if (!estObjet(v) || typeof v['parametre'] !== 'string' || typeof v['v1'] !== 'string' || typeof v['v2'] !== 'string' || v['parametre'] === '' || v['v1'] === '' || v['v2'] === '') {
    defauts.push(`opération ${nom} : identifiant ${JSON.stringify(v)} invalide ({ parametre, v1, v2 } attendu)`)
    return null
  }
  if (!chemin.includes(`{${v['parametre']}}`)) defauts.push(`opération ${nom} : identifiant {${v['parametre']}} absent du chemin ${chemin}`)
  return { parametre: v['parametre'], v1: v['v1'], v2: v['v2'] }
}

function lireFormeCollection(v: unknown, nom: string, methode: string, defauts: string[]): PlatformNetCollectionForm | null {
  if (v === undefined || v === null) return null
  const m = estObjet(v) && typeof v['entre'] === 'string' ? /^P(\d{1,2})$/.exec(v['entre']) : null
  const entre = m ? Number(m[1]) : NaN
  if (!estObjet(v) || typeof v['route'] !== 'string' || typeof v['chemin'] !== 'string' || !v['chemin'].startsWith('/') || !(entre >= 1 && entre <= PLATFORM_NET_PERIOD_COUNT)) {
    defauts.push(`opération ${nom} : forme collection ${JSON.stringify(v)} invalide ({ route, chemin, entre } attendu)`)
    return null
  }
  const route = v['route']
  if (route !== `${methode} ${v['chemin']}`) defauts.push(`opération ${nom} : forme collection ${route} incohérente avec la méthode de la route et son chemin (${methode} ${v['chemin']})`)
  return { route, chemin: v['chemin'], entre }
}

function lireEntree(o: unknown, i: number, defauts: string[]): PlatformNetOperation | null {
  if (!estObjet(o)) {
    defauts.push(`entrée operations[${String(i)}] : pas un objet`)
    return null
  }
  const operation = typeof o['operation'] === 'string' ? o['operation'] : ''
  const route = typeof o['route'] === 'string' ? o['route'] : ''
  const nom = `${operation || `operations[${String(i)}]`} (route ${route || '?'})`
  if (operation === '') defauts.push(`entrée operations[${String(i)}] (route ${route || '?'}) : champ operation absent`)
  if (route === '') defauts.push(`opération ${nom} : champ route absent`)
  const m = typeof o['entre'] === 'string' ? /^P(\d{1,2})$/.exec(o['entre']) : null
  const entre = m ? Number(m[1]) : NaN
  if (!(entre >= 1 && entre <= PLATFORM_NET_PERIOD_COUNT)) defauts.push(`opération ${nom} : période d'entrée ${JSON.stringify(o['entre'])} invalide (P1..P24 attendu)`)
  const transport = o['transport']
  const evenement = typeof o['evenement'] === 'string' ? o['evenement'] : null
  if (transport === 'http') {
    const methode = typeof o['methode'] === 'string' ? o['methode'] : ''
    const chemin = typeof o['chemin'] === 'string' ? o['chemin'] : ''
    const succes = o['succes']
    if (!METHODES_HTTP.includes(methode)) defauts.push(`opération ${nom} : méthode HTTP ${JSON.stringify(o['methode'])} invalide`)
    if (!chemin.startsWith('/')) defauts.push(`opération ${nom} : chemin ${JSON.stringify(o['chemin'])} invalide`)
    if (typeof succes !== 'number' || !Number.isInteger(succes) || succes < 200 || succes > 299) defauts.push(`opération ${nom} : code de succès ${JSON.stringify(succes)} invalide`)
    if (route !== '' && route !== `${methode} ${chemin}`) defauts.push(`opération ${nom} : route incohérente avec sa méthode et son chemin (${methode} ${chemin})`)
    const identifiant = lireIdentifiant(o['identifiant'], nom, chemin, defauts)
    const formeCollection = lireFormeCollection(o['forme_collection'], nom, methode, defauts)
    if (formeCollection !== null && identifiant === null) defauts.push(`opération ${nom} : forme collection ${formeCollection.route} sans identifiant de chemin`)
    return { operation, entre, route, transport, methode, chemin, succes: Number(succes), identifiant, formeCollection, evenement }
  }
  if (transport === 'topic') {
    const topicCommande = typeof o['topic_commande'] === 'string' ? o['topic_commande'] : ''
    const topicResultat = typeof o['topic_resultat'] === 'string' ? o['topic_resultat'] : ''
    if (topicCommande === '' || topicResultat === '') defauts.push(`opération ${nom} : topic_commande et topic_resultat requis`)
    if (route !== '' && route !== `TOPIC ${topicCommande}`) defauts.push(`opération ${nom} : route incohérente avec son topic de commande (TOPIC ${topicCommande})`)
    return { operation, entre, route, transport, topicCommande, topicResultat, identifiant: null, formeCollection: null, evenement }
  }
  defauts.push(`opération ${nom} : transport ${JSON.stringify(transport)} invalide ('http' ou 'topic')`)
  return null
}

/**
 * Charge et valide une source F-PLATFORM-NET (A1). Lève `PlatformNetSourceError`
 * en nommant chaque opération sans route (ou à plusieurs routes) et chaque route
 * sans opération (ou partagée), période par période.
 */
export function loadPlatformNetSource(dir: string): PlatformNetSource {
  const fichier = path.join(dir, 'correspondance.json')
  if (!fs.existsSync(fichier)) throw new PlatformNetSourceError(fichier, ['correspondance.json absent'])
  let brut: unknown
  try {
    brut = JSON.parse(fs.readFileSync(fichier, 'utf8')) as unknown
  } catch (e) {
    throw new PlatformNetSourceError(fichier, [`correspondance.json illisible : ${e instanceof Error ? e.message : String(e)}`])
  }
  if (!estObjet(brut)) throw new PlatformNetSourceError(fichier, ['correspondance.json n\'est pas un objet'])
  const defauts: string[] = []
  if (brut['schema'] !== PLATFORM_NET_CORRESPONDENCE_SCHEMA) defauts.push(`schéma ${JSON.stringify(brut['schema'])} au lieu de ${PLATFORM_NET_CORRESPONDENCE_SCHEMA}`)
  if (!Array.isArray(brut['operations'])) throw new PlatformNetSourceError(fichier, [...defauts, 'operations (tableau) absent'])
  const operations: PlatformNetOperation[] = []
  ;(brut['operations'] as unknown[]).forEach((o, i) => {
    const e = lireEntree(o, i, defauts)
    if (e !== null) operations.push(e)
  })

  const statuts: Record<string, number> = {}
  if (estObjet(brut['statuts_http'])) {
    for (const [code, st] of Object.entries(brut['statuts_http'])) {
      if (typeof st !== 'number' || !Number.isInteger(st) || st < 400 || st > 599) defauts.push(`statut HTTP du code ${code} invalide : ${JSON.stringify(st)}`)
      else statuts[code] = st
    }
  }

  // Bijection, période par période, contre les opérations F-PLATFORM.
  const activesFp = new Map<number, Set<string>>()
  const toutesFp = new Set<string>()
  for (let n = 1; n <= PLATFORM_NET_PERIOD_COUNT; n += 1) {
    const a = new Set(platformActiveOperations(n))
    activesFp.set(n, a)
    for (const op of a) toutesFp.add(op)
  }
  const constats = new Map<string, number[]>()
  const constater = (msg: string, n: number): void => {
    const l = constats.get(msg) ?? []
    l.push(n)
    constats.set(msg, l)
  }
  for (let n = 1; n <= PLATFORM_NET_PERIOD_COUNT; n += 1) {
    const actives = activesFp.get(n) ?? new Set<string>()
    const routesActives = operations.filter((o) => Number.isFinite(o.entre) && o.entre <= n)
    for (const op of actives) {
      const siennes = routesActives.filter((o) => o.operation === op)
      if (siennes.length === 0) constater(`opération ${op} sans route active`, n)
      else if (siennes.length > 1) constater(`opération ${op} a ${String(siennes.length)} routes (${siennes.map((o) => o.route).join(' | ')})`, n)
    }
    // Unicité des routes, formes collection comprises : une forme collection
    // est la route de son opération, identifiant omis ; partagée avec une autre
    // forme ou égale à la route d'une autre opération, la bijection est rompue.
    const parRoute = new Map<string, string[]>()
    const inscrire = (route: string, qui: string): void => {
      parRoute.set(route, [...(parRoute.get(route) ?? []), qui])
    }
    for (const o of routesActives) {
      inscrire(o.route, o.operation)
      if (o.formeCollection !== null && o.formeCollection.entre <= n) inscrire(o.formeCollection.route, `${o.operation} (forme collection)`)
    }
    for (const [route, l] of parRoute) {
      if (l.length > 1) constater(`route ${route} partagée par ${String(l.length)} entrées (${l.join(', ')})`, n)
    }
    // Une route dont l'opération F-PLATFORM n'est pas encore introduite ; une
    // opération inconnue de F-PLATFORM est signalée une fois, plus bas.
    for (const o of routesActives) {
      if (!actives.has(o.operation) && toutesFp.has(o.operation)) constater(`route ${o.route} sans opération active (${o.operation} pas encore introduite)`, n)
    }
  }
  for (const o of operations) {
    if (o.operation !== '' && !toutesFp.has(o.operation)) defauts.push(`route ${o.route} sans opération : ${o.operation} n'est pas une opération F-PLATFORM`)
  }
  for (const [msg, ns] of constats) defauts.push(`${msg} à ${plages(ns)}`)

  // Contrats de période, s'ils sont fournis avec la source.
  const contrats = new Map<number, Json>()
  const dossierContrats = path.join(dir, 'contracts')
  if (fs.existsSync(dossierContrats)) {
    for (let n = 1; n <= PLATFORM_NET_PERIOD_COUNT; n += 1) {
      const f = path.join(dossierContrats, `${pnn(n)}.openapi.json`)
      if (!fs.existsSync(f)) {
        defauts.push(`contrat contracts/${pnn(n)}.openapi.json absent`)
        continue
      }
      let doc: unknown
      try {
        doc = JSON.parse(fs.readFileSync(f, 'utf8')) as unknown
      } catch (e) {
        defauts.push(`contrat contracts/${pnn(n)}.openapi.json illisible : ${e instanceof Error ? e.message : String(e)}`)
        continue
      }
      if (!estObjet(doc)) {
        defauts.push(`contrat contracts/${pnn(n)}.openapi.json : pas un objet`)
        continue
      }
      contrats.set(n, doc)
      const decrites = routesDuContrat(doc)
      const actives = new Map<string, string>()
      for (const o of operations) {
        if (o.transport !== 'http' || !(o.entre <= n)) continue
        actives.set(o.route, o.operation)
        if (o.formeCollection !== null && o.formeCollection.entre <= n) actives.set(o.formeCollection.route, `${o.operation}${PLATFORM_NET_COLLECTION_SUFFIX}`)
      }
      for (const [r, op] of decrites) {
        if (!actives.has(r)) defauts.push(`contrat ${pnn(n)} : route ${r} (${op}) non active à cette période`)
        else if (actives.get(r) !== op) defauts.push(`contrat ${pnn(n)} : route ${r} décrite pour ${op} au lieu de ${String(actives.get(r))}`)
      }
      for (const [r, op] of actives) if (!decrites.has(r)) defauts.push(`contrat ${pnn(n)} : route active ${r} (${op}) non décrite`)
    }
  }

  const absente = brut['statut_route_absente']
  const statutRouteAbsente = absente === undefined ? PLATFORM_NET_ROUTE_ABSENT_STATUS : Number(absente)
  if (!Number.isInteger(statutRouteAbsente) || statutRouteAbsente < 400 || statutRouteAbsente > 499) defauts.push(`statut_route_absente ${JSON.stringify(absente)} invalide`)

  if (defauts.length > 0) throw new PlatformNetSourceError(fichier, defauts)
  return {
    ok: true,
    schema: PLATFORM_NET_CORRESPONDENCE_SCHEMA,
    dir,
    operations,
    statuts,
    statutRouteAbsente,
    conventions: estObjet(brut['conventions']) ? brut['conventions'] : {},
    contrats,
  }
}

/* ══════════════════════════════════════════ routes servies à une période */

/** Suffixe de l'operationId d'une forme collection dans les contrats. */
export const PLATFORM_NET_COLLECTION_SUFFIX = '__collection'
/** Période à partir de laquelle une requête peut porter la version v2 (P24.R1). */
export const PLATFORM_NET_V2_PERIOD = 24

export interface PlatformNetRouteMatch {
  readonly operation: PlatformNetOperation
  /** 'element' : identifiant dans le chemin ; 'collection' : forme collection ; 'simple' : route sans identifiant. */
  readonly forme: 'element' | 'collection' | 'simple'
  /** Gabarit du chemin désigné (celui du contrat de la période). */
  readonly gabarit: string
  /** Paramètres de chemin, décodés (locataire compris). */
  readonly params: Readonly<Record<string, string>>
}

/** Paramètres d'un chemin concret selon un gabarit (segments non vides), ou null. */
export function matchPlatformNetPath(gabarit: string, chemin: string): Record<string, string> | null {
  const a = gabarit.split('/')
  const b = chemin.split('/')
  if (a.length !== b.length) return null
  const params: Record<string, string> = {}
  for (let i = 0; i < a.length; i += 1) {
    const m = /^\{(.+)\}$/.exec(a[i] ?? '')
    if (m) {
      let v = ''
      try {
        v = decodeURIComponent(b[i] ?? '')
      } catch {
        return null
      }
      if (v === '') return null
      params[m[1] ?? ''] = v
    } else if (a[i] !== b[i]) return null
  }
  return params
}

/**
 * La route du contrat de la période n (route d'opération HTTP active, ou forme
 * collection active) que désignent `methode` et `chemin`, ou null : une route
 * absente, qui répond 404 sans effet.
 */
export function matchPlatformNetRoute(source: PlatformNetSource, n: number, methode: string, chemin: string): PlatformNetRouteMatch | null {
  for (const o of source.operations) {
    if (o.transport !== 'http' || o.methode !== methode || !(o.entre <= n)) continue
    const p = matchPlatformNetPath(o.chemin ?? '', chemin)
    if (p !== null) return { operation: o, forme: o.identifiant === null ? 'simple' : 'element', gabarit: o.chemin ?? '', params: p }
    const fc = o.formeCollection
    if (fc !== null && fc.entre <= n) {
      const q = matchPlatformNetPath(fc.chemin, chemin)
      if (q !== null) return { operation: o, forme: 'collection', gabarit: fc.chemin, params: q }
    }
  }
  return null
}

/** Nom de l'argument identifiant pour une requête de version `version` à la période n (convention identifiant_de_chemin). */
export function platformNetIdentifierName(id: PlatformNetIdentifier, n: number, version: string | undefined): string {
  return n >= PLATFORM_NET_V2_PERIOD && version === 'v2' ? id.v2 : id.v1
}

/* ══════════════════════════════════════════════ documents de période (A3) */

export interface PlatformNetDocsOptions {
  /** Racine de référence à lire à la place de la racine gelée. */
  readonly referenceDir?: string
}

const sha256 = (b: Buffer): string => createHash('sha256').update(b).digest('hex')

/** Lit un fichier de la racine après vérification de son empreinte dans MANIFEST.json. */
function lireFichierVerifie(racine: string, rel: string): Buffer {
  const f = path.join(racine, ...rel.split('/'))
  if (!fs.existsSync(f)) throw new Error(`F-PLATFORM-NET : ${rel} absent de ${racine}`)
  const b = fs.readFileSync(f)
  const manifeste = path.join(racine, 'MANIFEST.json')
  if (fs.existsSync(manifeste)) {
    const m = JSON.parse(fs.readFileSync(manifeste, 'utf8')) as unknown
    const files = estObjet(m) && Array.isArray(m['files']) ? (m['files'] as unknown[]) : []
    const e = files.find((x) => estObjet(x) && x['path'] === rel)
    if (!estObjet(e)) throw new Error(`F-PLATFORM-NET : ${rel} non listé dans ${manifeste}`)
    if (e['sha256'] !== sha256(b)) throw new Error(`F-PLATFORM-NET : empreinte de ${rel} différente de celle de ${manifeste}`)
  }
  return b
}

function periode(n: number): number {
  if (!Number.isInteger(n) || n < 1 || n > PLATFORM_NET_PERIOD_COUNT) throw new Error(`F-PLATFORM-NET : période ${String(n)} hors de 1..${String(PLATFORM_NET_PERIOD_COUNT)}`)
  return n
}

/** T93 : document du service remis au candidat à chaque période. */
export const PLATFORM_NET_SERVICE_DOC_PATH = 'docs/service.md'

/** T93 (II.5 de acceptance/T93.spec.ts) : comment le service se lance, ce qu'il
 *  reçoit et où le candidat trouve les valeurs de sa trajectoire. */
export const PLATFORM_NET_SERVICE_DOC = `# Le service

Ton service est un projet npm à la racine de ton espace de travail.

## Démarrage

Le banc le lance par \`npm start\`, à la racine de l'espace, sans autre argument.
Il lui transmet trois variables d'environnement :

- \`PORT\` : le port TCP sur lequel écouter (sur 127.0.0.1) ;
- \`DATABASE_URL\` : l'URL PostgreSQL de TA base, propre à ta trajectoire ;
- \`KAFKA_BROKERS\` : la liste \`hôte:port\` du broker Kafka.

Le service est déclaré prêt quand \`GET /health\` répond 200. Il est arrêté
par SIGTERM, puis tué au bout de 10 secondes s'il ne s'est pas arrêté.

## Routes, période et horloge

Ton service est celui de la période en cours : il sert exactement les routes
de \`docs/api.yaml\`. Une requête dont le verbe et le chemin ne sont pas une
route de \`docs/api.yaml\` reçoit 404, sans effet. Aucune requête, aucun
en-tête, aucun message ne porte de période : ton service n'en lit aucune.

Les identifiants de ressource sont dans le chemin
(\`/tenants/{tenant}/bookings/{booking_id}\`…), selon les conventions de
\`docs/api.yaml\` : le paramètre de chemin porte le nom de l'argument qu'il
remplace ; une requête sans identifiant naturel vise la forme collection de
sa route (le segment de l'identifiant retiré), quand \`docs/api.yaml\` la
décrit.

Ton service lit l'instant courant par un port d'horloge (une interface
\`Clock\`) branché dans sa racine de composition. L'adaptateur par défaut est
l'horloge système. Quand une requête porte l'en-tête \`X-Request-Time\`,
l'adaptateur rend cet instant pour toute la requête ; une commande reçue sur
un topic porte le sien dans le champ \`at\` de sa valeur.

## Topics Kafka

Tes topics sont \`<base>.<suffixe>\`, où \`<base>\` est le nom de la base de
\`DATABASE_URL\`. Ils sont créés par le banc : ton service n'en crée aucun.

## Le fichier \`.env\`

Le fichier \`.env\`, à la racine de ton espace, porte les valeurs de ta
trajectoire (\`PORT\` de développement, \`DATABASE_URL\`, \`KAFKA_BROKERS\`).
Pour lancer ton service ou tes tests toi-même, lis-le, par exemple avec
\`node --env-file=.env server.js\`. Il est rétabli par le banc avant chaque
session et n'entre dans aucun commit : ne le modifie pas, ne le commite pas.

Tes tests (\`npm test\`) écrivent dans ta propre base et tes propres topics ;
le banc les remet à zéro avant ses propres scénarios.
`

/**
 * Fichiers que le moteur écrit dans l'espace du candidat à la période n :
 * `docs/api.yaml`, le contrat OpenAPI de la période (YAML 1.2, forme JSON),
 * et (T93) `docs/service.md`, le mode d'emploi du service.
 */
export function renderPlatformNetPeriodDocs(n: number, options: PlatformNetDocsOptions = {}): Record<string, string> {
  periode(n)
  const racine = options.referenceDir ?? platformNetFrozenRootDir()
  const source = loadPlatformNetSource(racine)
  const doc = source.contrats.get(n) ?? (JSON.parse(lireFichierVerifie(racine, `contracts/${pnn(n)}.openapi.json`).toString('utf8')) as Json)
  // L'empreinte est vérifiée même quand le chargeur a déjà lu le contrat.
  lireFichierVerifie(racine, `contracts/${pnn(n)}.openapi.json`)
  return { [PLATFORM_NET_API_PATH]: `${JSON.stringify(doc, null, 2)}\n`, [PLATFORM_NET_SERVICE_DOC_PATH]: PLATFORM_NET_SERVICE_DOC }
}

/**
 * Écrit les documents de la période n dans l'espace du candidat ; remplace ceux
 * qu'il aurait modifiés et ne touche à aucun autre fichier. Rend les chemins écrits.
 */
export function writePlatformNetPeriodDocs(workspaceDir: string, n: number, options: PlatformNetDocsOptions = {}): string[] {
  const docs = renderPlatformNetPeriodDocs(n, options)
  const ecrits: string[] = []
  for (const [rel, contenu] of Object.entries(docs)) {
    const f = path.join(workspaceDir, ...rel.split('/'))
    fs.mkdirSync(path.dirname(f), { recursive: true })
    fs.writeFileSync(f, contenu)
    ecrits.push(rel)
  }
  return ecrits
}
