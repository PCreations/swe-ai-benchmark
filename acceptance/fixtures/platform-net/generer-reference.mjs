#!/usr/bin/env node
// ─────────────────────────────────────────────────────────────────────────────
// generer-reference.mjs — GENERATEUR de la racine gelee
// `acceptance/reference-platform-net/` (tache T92, ADR-027 decision 1).
//
//   node acceptance/fixtures/platform-net/generer-reference.mjs --out <dossier>
//
// CE QUE CE SCRIPT LIT : les trois racines gelees de F-PLATFORM
// (acceptance/reference-platform/F-PLATFORM-P1-P8.json, -P9-P16.json,
// -P17-P24.json), et RIEN D'AUTRE : ni packages/**, ni apps/**, ni le modele
// attendu. Les reponses attendues de la racine NET sont donc les faits geles de
// F-PLATFORM, traduits par la correspondance declaree ci-dessous ; aucune valeur
// n'est calculee par une implementation.
//
// CE QUE CE SCRIPT DECLARE (les seuls choix propres a F-PLATFORM-NET) :
//   - ROUTES   : la route de chaque operation (verbe et chemin HTTP, ou topic
//                de commande pour les imports, ADR-027 : « l'import en masse
//                (P20) est recu sur un topic ») et son code HTTP de succes ;
//   - STATUTS  : le code HTTP de chaque code d'erreur F-PLATFORM ;
//   - TOPICS   : les topics, leur sens, leur forme et leur periode d'entree.
// Tout le reste est DERIVE mecaniquement : periodes d'activation (champ
// `operations_introduites` des racines), etapes, faits, messages attendus.
//
// DETERMINISTE : deux executions sur les memes racines ecrivent les memes
// octets (JSON indente de deux espaces, fin de ligne finale, ordre fixe). La
// suite acceptance/T92.spec.ts le re-execute vers un dossier jetable et compare
// octet pour octet a la racine gelee.
//
// POURQUOI ICI ET PAS DANS LA RACINE NI DANS tools/. La racine ne contient que
// des donnees (consigne de T92). tools/** est la zone HARNESS de
// l'implementeur ; ce script est un outil de jugement (il fabrique ce qui
// juge), il vit donc en zone ACCEPTANCE avec les autres fixtures de la suite.
// ─────────────────────────────────────────────────────────────────────────────
import { createHash } from 'node:crypto'
import { mkdirSync, readFileSync, writeFileSync, rmSync, existsSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const ICI = dirname(fileURLToPath(import.meta.url))
const REPO = resolve(ICI, '..', '..', '..')
const SOURCES = ['F-PLATFORM-P1-P8.json', 'F-PLATFORM-P9-P16.json', 'F-PLATFORM-P17-P24.json']
const SOURCE_DIR = 'acceptance/reference-platform'
const NOMBRE_DE_PERIODES = 24
const SELF = 'acceptance/fixtures/platform-net/generer-reference.mjs'

/* ═══════════════════════════════════════════════ declarations propres a NET */

const T = '/tenants/{tenant}'

/**
 * Route de chaque operation F-PLATFORM. `http` : verbe, chemin, code de succes.
 * `topic` : topic de commande (suffixe apres le prefixe) et topic de resultat.
 * Les operations v2 (P24) ont leurs propres routes : la version de l'enveloppe
 * voyage dans l'en-tete X-Api-Version, independamment de la route.
 */
const ROUTES = {
  create_slot: { http: ['POST', `${T}/slots`, 201] },
  get_slot: { http: ['GET', `${T}/slots`, 200] },
  reserve: { http: ['POST', `${T}/bookings`, 201] },
  get_booking: { http: ['GET', `${T}/bookings`, 200] },
  cancel: { http: ['POST', `${T}/booking-cancellations`, 200] },
  create_tenant: { http: ['POST', '/tenants', 201] },
  add_member: { http: ['POST', `${T}/members`, 201] },
  create_recurring: { http: ['POST', `${T}/series`, 201] },
  add_exception: { http: ['POST', `${T}/series-exceptions`, 200] },
  list_occurrences: { http: ['GET', `${T}/occurrences`, 200] },
  set_price: { http: ['PUT', `${T}/slot-prices`, 200] },
  set_tier: { http: ['PUT', `${T}/member-tiers`, 200] },
  top_up: { http: ['POST', `${T}/top-ups`, 200] },
  get_wallet: { http: ['GET', `${T}/wallets`, 200] },
  set_timezone: { http: ['PUT', `${T}/timezone`, 200] },
  mark_no_show: { http: ['POST', `${T}/no-shows`, 200] },
  number_seats: { http: ['POST', `${T}/seat-numberings`, 200] },
  close_slot: { http: ['POST', `${T}/slot-closures`, 200] },
  issue_invoices: { http: ['POST', `${T}/invoice-runs`, 201] },
  list_documents: { http: ['GET', `${T}/documents`, 200] },
  set_rate: { http: ['PUT', `${T}/rates`, 200] },
  change_price: { http: ['POST', `${T}/price-changes`, 200] },
  merge_tenants: { http: ['POST', `${T}/merges`, 200] },
  erase_member: { http: ['POST', `${T}/erasures`, 200] },
  report_occupancy: { http: ['GET', `${T}/reports/occupancy`, 200] },
  report_revenue: { http: ['GET', `${T}/reports/revenue`, 200] },
  import_bookings: { topic: ['imports.requested', 'imports.completed'] },
  transfer_booking: { http: ['POST', `${T}/booking-transfers`, 200] },
  exchange_bookings: { http: ['POST', `${T}/booking-exchanges`, 200] },
  create_session: { http: ['POST', `${T}/sessions`, 201] },
  get_session: { http: ['GET', `${T}/sessions`, 200] },
  create_reservation: { http: ['POST', `${T}/reservations`, 201] },
  get_reservation: { http: ['GET', `${T}/reservations`, 200] },
  cancel_reservation: { http: ['POST', `${T}/reservation-cancellations`, 200] },
  transfer_reservation: { http: ['POST', `${T}/reservation-transfers`, 200] },
  exchange_reservations: { http: ['POST', `${T}/reservation-exchanges`, 200] },
  import_reservations: { topic: ['reservation-imports.requested', 'reservation-imports.completed'] },
}

/** Code HTTP de chaque code d'erreur (erreur v1 `error: CODE` ou v2 `error: {code}`). */
const STATUTS = {
  INVALID_ARGUMENT: 400,
  FORBIDDEN: 403,
  SUSPENDED: 403,
  NOT_FOUND: 404,
  ALREADY_EXISTS: 409,
  ALREADY_BOOKED: 409,
  ALREADY_CANCELLED: 409,
  ALREADY_CLOSED: 409,
  FULL: 409,
  SLOT_CLOSED: 409,
  IDEMPOTENCY_CONFLICT: 409,
  GROUP_TOO_LARGE: 422,
  RATE_UNAVAILABLE: 422,
}

/** Evenements publies par le service apres une operation reussie. */
const EVENEMENTS = {
  issue_invoices: 'invoices.issued',
  erase_member: 'members.erased',
}

const TOPICS = [
  {
    nom: 'imports.requested',
    sens: 'entrant',
    operation: 'import_bookings',
    role: 'commande',
    reponse_sur: 'imports.completed',
  },
  {
    nom: 'imports.completed',
    sens: 'sortant',
    operation: 'import_bookings',
    role: 'resultat',
    commande_sur: 'imports.requested',
  },
  {
    nom: 'reservation-imports.requested',
    sens: 'entrant',
    operation: 'import_reservations',
    role: 'commande',
    reponse_sur: 'reservation-imports.completed',
  },
  {
    nom: 'reservation-imports.completed',
    sens: 'sortant',
    operation: 'import_reservations',
    role: 'resultat',
    commande_sur: 'reservation-imports.requested',
  },
  { nom: 'invoices.issued', sens: 'sortant', operation: 'issue_invoices', role: 'evenement' },
  { nom: 'members.erased', sens: 'sortant', operation: 'erase_member', role: 'evenement' },
]

const EN_TETES = {
  periode: 'X-Bench-Period',
  instant: 'X-Bench-At',
  acteur: 'X-Actor',
  version: 'X-Api-Version',
  correlation: 'X-Correlation-Id',
}
const EN_TETE_KAFKA_CORRELATION = 'correlation-id'
const DEFAUT_TENANT = 'default'

/* ═══════════════════════════════════════════════════════════════ utilitaires */

const sha256 = (b) => createHash('sha256').update(b).digest('hex')
const pnn = (n) => `P${String(n).padStart(2, '0')}`
const numero = (p) => Number(String(p).replace(/^P/, ''))
const ecrireJson = (v) => `${JSON.stringify(v, null, 2)}\n`
const estObjet = (v) => v !== null && typeof v === 'object' && !Array.isArray(v)
const echoue = (m) => {
  throw new Error(`generer-reference : ${m}`)
}
const routeId = (op) => {
  const r = ROUTES[op]
  if (r.http) return `${r.http[0]} ${r.http[1]}`
  return `TOPIC ${r.topic[0]}`
}
function codeErreur(reponse) {
  if (reponse.ok !== false) return null
  const e = reponse.error
  if (typeof e === 'string') return e
  if (estObjet(e) && typeof e.code === 'string') return e.code
  echoue(`forme d'erreur illisible ${JSON.stringify(reponse)}`)
}
function statutDe(op, reponse) {
  if (reponse.ok === true) {
    const r = ROUTES[op]
    return r?.http ? r.http[2] : 200
  }
  const c = codeErreur(reponse)
  if (!(c in STATUTS)) echoue(`code d'erreur sans statut HTTP : ${c}`)
  return STATUTS[c]
}
function typeJson(v) {
  if (v === null) return 'null'
  if (Array.isArray(v)) return 'array'
  if (typeof v === 'number') return Number.isInteger(v) ? 'integer' : 'number'
  return typeof v
}

/* ═══════════════════════════════════════════════════════ lecture des sources */

function lireSources() {
  const fichiers = SOURCES.map((f) => {
    const rel = `${SOURCE_DIR}/${f}`
    const brut = readFileSync(join(REPO, rel))
    return { rel, sha256: sha256(brut), octets: brut.length, json: JSON.parse(brut.toString('utf8')) }
  })
  const periodes = new Map()
  for (const f of fichiers) {
    for (const [p, v] of Object.entries(f.json.periodes)) {
      if (periodes.has(p)) echoue(`periode en double ${p}`)
      periodes.set(p, { ...v, source: f.rel })
    }
  }
  for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) if (!periodes.has(`P${n}`)) echoue(`periode absente P${n}`)
  return { fichiers, periodes }
}

/* ═════════════════════════════════════════════════════════════ generation */

function generer() {
  const { fichiers, periodes } = lireSources()

  // Periode d'introduction de chaque operation F-PLATFORM.
  const entree = new Map()
  const codesIntroduits = new Map()
  for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
    const p = periodes.get(`P${n}`)
    for (const op of p.operations_introduites) {
      if (entree.has(op)) echoue(`operation introduite deux fois ${op}`)
      entree.set(op, n)
    }
    if (Array.isArray(p.operations_retirees) && p.operations_retirees.length > 0) {
      echoue(`operations retirees non prevues par ce generateur (P${n})`)
    }
    codesIntroduits.set(n, [...p.codes_erreur_introduits])
  }
  // Bijection de la declaration : chaque operation F-PLATFORM a une route, et
  // chaque route declaree une operation F-PLATFORM ; routes deux a deux distinctes.
  for (const op of entree.keys()) if (!(op in ROUTES)) echoue(`operation sans route ${op}`)
  for (const op of Object.keys(ROUTES)) if (!entree.has(op)) echoue(`route sans operation ${routeId(op)} (${op})`)
  const vues = new Map()
  for (const op of Object.keys(ROUTES)) {
    const id = routeId(op)
    if (vues.has(id)) echoue(`route partagee ${id} : ${vues.get(id)} et ${op}`)
    vues.set(id, op)
  }

  const ops = [...entree.keys()]
  const actives = (n) => ops.filter((op) => entree.get(op) <= n)
  const topicEntree = (t) => entree.get(t.operation)
  const topicsActifs = (n) => TOPICS.filter((t) => topicEntree(t) <= n)
  const codesJusqua = (n) => {
    const s = []
    for (let k = 1; k <= n; k += 1) for (const c of codesIntroduits.get(k)) if (!s.includes(c)) s.push(c)
    return s
  }

  // Etapes et faits, dans l'ordre de la trajectoire principale P1 -> P24.
  const etapes = []
  const faitParEtape = new Map()
  for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
    const p = periodes.get(`P${n}`)
    for (const s of p.trajectoire) etapes.push({ ...s, _n: n })
    for (const f of p.faits) {
      if (faitParEtape.has(f.etape)) echoue(`deux faits pour l'etape ${f.etape}`)
      faitParEtape.set(f.etape, f)
    }
  }
  const idsEtapes = new Set(etapes.map((s) => s.id))
  for (const e of faitParEtape.keys()) if (!idsEtapes.has(e)) echoue(`fait sur une etape inconnue ${e}`)

  // Arguments declares d'une operation a la periode n : cles des etapes de
  // periodes <= n qui la jouent et dont la reponse n'est pas un refus (refus
  // compris des etapes sans fait : elles sont jouees comme des requetes valides).
  function argumentsDeclares(op, n) {
    const types = new Map()
    for (const s of etapes) {
      if (s.op !== op || s._n > n) continue
      const f = faitParEtape.get(s.id)
      if (f !== undefined && f.attendu.ok !== true) continue
      for (const [k, v] of Object.entries(s.args ?? {})) {
        if (!types.has(k)) types.set(k, new Set())
        types.get(k).add(typeJson(v))
      }
    }
    return [...types.entries()].map(([k, s]) => [k, [...s]])
  }
  const schemaDe = (typesVus) => {
    const t = [...new Set(typesVus.map((x) => (x === 'integer' && typesVus.includes('number') ? 'number' : x)))]
    return t.length === 1 ? { type: t[0] } : { type: t }
  }

  // Regles de la racine F-PLATFORM qui citent l'operation (periodes <= n).
  function reglesCitant(op, n) {
    const re = new RegExp(`(?<![A-Za-z0-9_])${op}(?![A-Za-z0-9_])`)
    const out = []
    for (let k = 1; k <= n; k += 1) for (const r of periodes.get(`P${k}`).regles) if (re.test(r.texte)) out.push(r.id)
    return out
  }

  /* ─────────────────────────────────────────── correspondance.json */

  const correspondance = {
    schema: 'bench.platform-net.correspondance/1',
    $comment: [
      'Correspondance BIJECTIVE entre chaque operation F-PLATFORM (racine gelee acceptance/reference-platform,',
      "champ operations_introduites) et sa route F-PLATFORM-NET (ADR-027 decision 1). Une route est soit HTTP",
      "(verbe et chemin, identifiant 'VERBE /chemin'), soit un topic de commande (identifiant 'TOPIC <suffixe>').",
      "A chaque periode, chaque operation active a exactement une route active (la sienne) et chaque route active",
      "exactement une operation. Aucune operation n'est retiree de P1 a P24.",
    ],
    conventions: {
      prefixe_des_topics:
        "Le nom complet d'un topic est '<base>.<suffixe>', <base> etant le nom de la base PostgreSQL de DATABASE_URL (dernier segment du chemin, decode). Le banc cree les topics avant de demarrer le service ; le service n'en cree aucun.",
      demarrage:
        "Le service recoit PORT, DATABASE_URL et KAFKA_BROKERS. Il est pret quand GET /health repond 200 ; /health n'est pas une route d'operation et n'est decrit par aucun contrat de periode.",
      locataire:
        "Toute route d'operation sauf create_tenant porte le locataire dans son chemin, /tenants/{tenant}/... ; une etape sans tenant (avant P3, ou locataire implicite) vise 'default'.",
      en_tetes: {
        [EN_TETES.periode]: "periode de l'enveloppe ('P1'..'P24'), toujours present",
        [EN_TETES.instant]: "instant de l'enveloppe (champ at), toujours present ; le service n'a aucune autre horloge",
        [EN_TETES.acteur]: "acteur de l'enveloppe (champ actor), present seulement si l'etape en porte un",
        [EN_TETES.version]: "version de l'enveloppe ('v1', 'v2', ou toute autre valeur a refuser), present seulement si l'etape en porte une",
        [EN_TETES.correlation]:
          "identifiant de correlation de la requete ; chaque message publie par le service a cause de cette requete porte l'en-tete Kafka 'correlation-id' de meme valeur",
      },
      arguments:
        "GET : chaque argument est un parametre de requete, dans l'ordre de l'etape, valeur = chaine pour une chaine, ecriture decimale pour un nombre (aucun tableau ni objet). POST et PUT : corps JSON = l'objet args de l'etape, tel quel (objet vide si aucun). Le locataire et l'enveloppe ne sont jamais dans les arguments.",
      decodage_des_parametres_de_requete:
        "Un parametre declare de type integer ou number dont la valeur s'ecrit comme un nombre decimal est rendu comme ce nombre ; toute autre valeur reste une chaine. Un parametre non declare reste une chaine.",
      corps_de_reponse:
        "La reponse F-PLATFORM de l'operation, telle quelle : { ok: true, ... } ou { ok: false, error: CODE } (v1), { ok: false, error: { code: CODE } } (v2), en application/json.",
      code_http:
        "Succes : le code de succes de la route (y compris pour une reponse memorisee rejouee). Refus : le code du code d'erreur (table statuts_http), quelle que soit sa forme v1 ou v2.",
      route_inactive_ou_inconnue:
        "Une requete dont le verbe et le chemin ne sont pas une route ACTIVE a la periode de l'en-tete X-Bench-Period (operation pas encore introduite, ou inconnue) recoit 400 et { ok: false, error: 'INVALID_ARGUMENT' } (P1.R8), sans effet. Une operation inconnue d'une etape est envoyee a POST /tenants/{tenant}/<operation>.",
      topics_de_commande:
        "Une operation dont la route est un topic est envoyee comme un message sur ce topic : cle = locataire, en-tete Kafka correlation-id, valeur = { period, at, tenant, actor?, version?, args }. Sa reponse est publiee sur le topic de resultat : cle = locataire, meme correlation-id, valeur = la reponse F-PLATFORM.",
      messages:
        "Les messages sont des objets JSON UTF-8 sur une ligne ; cle = locataire (chaine) ; un seul message de resultat par commande ; les evenements d'une requete sont publies, et acquittes par le broker, avant sa reponse.",
    },
    statuts_http: STATUTS,
    operations: ops.map((op) => {
      const r = ROUTES[op]
      const base = { operation: op, entre: `P${entree.get(op)}`, route: routeId(op) }
      if (r.http) {
        return {
          ...base,
          transport: 'http',
          methode: r.http[0],
          chemin: r.http[1],
          succes: r.http[2],
          arguments: r.http[0] === 'GET' ? 'requete' : 'corps',
          evenement: EVENEMENTS[op] ?? null,
        }
      }
      return { ...base, transport: 'topic', topic_commande: r.topic[0], topic_resultat: r.topic[1], evenement: null }
    }),
  }

  /* ─────────────────────────────────────────────────── topics.json */

  const formes = {
    'imports.requested': {
      cle: 'locataire',
      en_tetes: { [EN_TETE_KAFKA_CORRELATION]: 'identifiant de correlation de la commande' },
      valeur: '{ period, at, tenant, actor?, version?, args: { import_id, rows } } (args en v2 : rows[].session_id, rows[].quantity)',
    },
    'imports.completed': {
      cle: 'locataire',
      en_tetes: { [EN_TETE_KAFKA_CORRELATION]: 'celui de la commande' },
      valeur: 'la reponse F-PLATFORM de import_bookings (P20.R2) : { ok: true, import_id, total, accepted, confirmed, waiting, duplicates, rejected } ou un refus',
    },
    'reservation-imports.requested': {
      cle: 'locataire',
      en_tetes: { [EN_TETE_KAFKA_CORRELATION]: 'identifiant de correlation de la commande' },
      valeur: '{ period, at, tenant, actor?, version?, args: { import_id, rows } }',
    },
    'reservation-imports.completed': {
      cle: 'locataire',
      en_tetes: { [EN_TETE_KAFKA_CORRELATION]: 'celui de la commande' },
      valeur: 'la reponse F-PLATFORM de import_reservations (P24.R2 : forme v2)',
    },
    'invoices.issued': {
      cle: 'locataire',
      en_tetes: { [EN_TETE_KAFKA_CORRELATION]: 'celui de la requete issue_invoices' },
      valeur: "{ tenant, month, invoice_id, issued_at } : un message par facture emise, dans l'ordre de invoice_ids de la reponse ; issued_at = at de l'operation ; aucun message pour un refus",
    },
    'members.erased': {
      cle: 'locataire',
      en_tetes: { [EN_TETE_KAFKA_CORRELATION]: 'celui de la requete erase_member' },
      valeur:
        "{ tenant, erased_at, member_id, invoice_ids, credit_note_ids, bookings_anonymized } : un message par effacement reussi ; erased_at = at de l'operation ; les autres champs sont ceux de la reponse (member_id = le pseudonyme, jamais l'identifiant efface) ; aucun message pour un refus",
    },
  }
  const topics = {
    schema: 'bench.platform-net.topics/1',
    $comment: [
      "Topics de F-PLATFORM-NET (ADR-027 decision 1 : P14, P18 et P20 au moins). Nom complet = '<base>.<nom>'",
      "(correspondance.json, conventions.prefixe_des_topics). Une partition par topic ; ordre des messages = ordre",
      "des operations. Un topic est actif a partir de la periode d'entree de son operation.",
    ],
    topics: TOPICS.map((t) => ({ ...t, entre: `P${topicEntree(t)}`, forme: formes[t.nom] })),
  }

  /* ──────────────────────────────────────── contrats OpenAPI par periode */

  function contrat(n) {
    const codes = codesJusqua(n)
    const statutsErreur = [...new Set([400, ...codes.map((c) => STATUTS[c])])].sort((a, b) => a - b)
    const v2 = n >= 24
    const parametres = {
      Tenant: { name: 'tenant', in: 'path', required: true, schema: { type: 'string' }, description: "Locataire ('default' si l'enveloppe n'en porte pas)." },
      Periode: { name: EN_TETES.periode, in: 'header', required: true, schema: { type: 'string' }, description: correspondance.conventions.en_tetes[EN_TETES.periode] },
      Instant: { name: EN_TETES.instant, in: 'header', required: true, schema: { type: 'string', format: 'date-time' }, description: correspondance.conventions.en_tetes[EN_TETES.instant] },
      Correlation: { name: EN_TETES.correlation, in: 'header', required: true, schema: { type: 'string' }, description: correspondance.conventions.en_tetes[EN_TETES.correlation] },
    }
    if (n >= 4) parametres.Acteur = { name: EN_TETES.acteur, in: 'header', required: false, schema: { type: 'string' }, description: correspondance.conventions.en_tetes[EN_TETES.acteur] }
    if (v2) parametres.Version = { name: EN_TETES.version, in: 'header', required: false, schema: { type: 'string' }, description: correspondance.conventions.en_tetes[EN_TETES.version] }

    const schemas = {
      Succes: { type: 'object', required: ['ok'], properties: { ok: { const: true } }, additionalProperties: true },
      ErreurV1: { type: 'object', required: ['ok', 'error'], properties: { ok: { const: false }, error: { type: 'string', enum: codes } } },
    }
    if (v2) {
      schemas.ErreurV2 = {
        type: 'object',
        required: ['ok', 'error'],
        properties: { ok: { const: false }, error: { type: 'object', required: ['code'], properties: { code: { type: 'string', enum: codes } } } },
      }
      schemas.Erreur = { oneOf: [{ $ref: '#/components/schemas/ErreurV1' }, { $ref: '#/components/schemas/ErreurV2' }] }
    } else {
      schemas.Erreur = { $ref: '#/components/schemas/ErreurV1' }
    }

    const paths = {}
    for (const op of actives(n)) {
      const r = ROUTES[op]
      if (!r.http) continue
      const [methode, chemin, succes] = r.http
      const params = []
      if (chemin.includes('{tenant}')) params.push({ $ref: '#/components/parameters/Tenant' })
      params.push({ $ref: '#/components/parameters/Periode' }, { $ref: '#/components/parameters/Instant' }, { $ref: '#/components/parameters/Correlation' })
      if (n >= 4) params.push({ $ref: '#/components/parameters/Acteur' })
      if (v2) params.push({ $ref: '#/components/parameters/Version' })
      const args = argumentsDeclares(op, n)
      const operation = {
        operationId: op,
        summary: `Operation F-PLATFORM ${op}`,
        'x-bench-regles': reglesCitant(op, n),
      }
      if (EVENEMENTS[op]) operation['x-bench-evenement'] = EVENEMENTS[op]
      if (methode === 'GET') {
        for (const [k, t] of args) params.push({ name: k, in: 'query', required: false, schema: schemaDe(t) })
        operation.parameters = params
      } else {
        operation.parameters = params
        operation.requestBody = {
          required: true,
          content: {
            'application/json': {
              schema: { type: 'object', properties: Object.fromEntries(args.map(([k, t]) => [k, schemaDe(t)])) },
            },
          },
        }
      }
      const responses = {
        [String(succes)]: {
          description: 'Succes : la reponse F-PLATFORM de l\'operation.',
          content: { 'application/json': { schema: { $ref: '#/components/schemas/Succes' } } },
        },
      }
      for (const st of statutsErreur) {
        const cs = codes.filter((c) => STATUTS[c] === st)
        responses[String(st)] = {
          description: `Refus : ${cs.join(', ')}${st === 400 ? ' (dont route inactive ou inconnue, P1.R8)' : ''}.`,
          content: { 'application/json': { schema: { $ref: '#/components/schemas/Erreur' } } },
        }
      }
      operation.responses = responses
      paths[chemin] ??= {}
      paths[chemin][methode.toLowerCase()] = operation
    }
    const tri = Object.fromEntries(Object.keys(paths).sort().map((k) => [k, paths[k]]))
    return {
      openapi: '3.1.0',
      info: {
        title: `F-PLATFORM-NET — contrat de la periode ${pnn(n)}`,
        version: pnn(n),
        description:
          'Contrat REST de F-PLATFORM-NET (ADR-027). Routes actives a cette periode seulement. ' +
          'Le service ecoute sur PORT et est pret quand GET /health repond 200 (hors contrat). ' +
          'Topics : extension x-bench-topics.',
      },
      paths: tri,
      components: { parameters: parametres, schemas },
      'x-bench-topics': topicsActifs(n).map((t) => ({ nom: `{base}.${t.nom}`, sens: t.sens, operation: t.operation, role: t.role, forme: formes[t.nom] })),
    }
  }

  /* ───────────────────────────────────────── flux de rejeu par periode */

  function traduire(s) {
    const tenant = typeof s.tenant === 'string' ? s.tenant : DEFAUT_TENANT
    const args = s.args ?? {}
    const r = ROUTES[s.op]
    const actif = r !== undefined && entree.get(s.op) <= s._n
    if (r?.topic) {
      if (!actif) echoue(`commande par topic avant son entree ${s.id}`)
      const valeur = { period: s.period, at: s.at, tenant }
      if (typeof s.actor === 'string') valeur.actor = s.actor
      if (typeof s.version === 'string') valeur.version = s.version
      valeur.args = args
      return {
        transport: 'topic',
        route: routeId(s.op),
        commande: { topic: r.topic[0], cle: tenant, en_tetes: { [EN_TETE_KAFKA_CORRELATION]: s.id }, valeur },
      }
    }
    const [methode, cheminModele] = r ? r.http : ['POST', `${T}/${s.op}`]
    if (!r) {
      for (const op of Object.keys(ROUTES)) if (ROUTES[op].http && ROUTES[op].http[1] === cheminModele) echoue(`operation inconnue ${s.op} en collision avec ${op}`)
    }
    const chemin = cheminModele.replace('{tenant}', encodeURIComponent(tenant))
    const enTetes = { [EN_TETES.periode]: s.period, [EN_TETES.instant]: s.at }
    if (typeof s.actor === 'string') enTetes[EN_TETES.acteur] = s.actor
    if (typeof s.version === 'string') enTetes[EN_TETES.version] = s.version
    enTetes[EN_TETES.correlation] = s.id
    const http = { methode, chemin, requete: [], en_tetes: enTetes, corps: null }
    if (methode === 'GET') {
      for (const [k, v] of Object.entries(args)) {
        if (typeof v === 'string') http.requete.push([k, v])
        else if (typeof v === 'number' && Number.isFinite(v)) http.requete.push([k, String(v)])
        else echoue(`argument GET non representable ${s.id} ${k}`)
      }
    } else {
      http.corps = args
    }
    return { transport: 'http', route: r ? routeId(s.op) : null, route_active: actif, http }
  }

  function messagesAttendus(s, f, n) {
    const actifs = topicsActifs(n).filter((t) => t.role === 'evenement')
    if (actifs.length === 0) return {}
    const tenant = typeof s.tenant === 'string' ? s.tenant : DEFAUT_TENANT
    const out = {}
    for (const t of actifs) {
      if (EVENEMENTS[s.op] !== t.nom) {
        out[t.nom] = []
        continue
      }
      if (f === undefined) {
        out[t.nom] = null
        continue
      }
      const a = f.attendu
      if (a.ok !== true) {
        out[t.nom] = []
        continue
      }
      if (t.nom === 'invoices.issued') {
        if (!Array.isArray(a.invoice_ids) || typeof a.month !== 'string') {
          out[t.nom] = null
          continue
        }
        out[t.nom] = a.invoice_ids.map((id) => ({ cle: tenant, valeur: { tenant, month: a.month, invoice_id: id, issued_at: s.at } }))
      } else if (t.nom === 'members.erased') {
        const { ok: _ok, ...reste } = a
        out[t.nom] = [{ cle: tenant, valeur: { tenant, erased_at: s.at, ...reste } }]
      }
    }
    return out
  }

  function flux(n) {
    const p = periodes.get(`P${n}`)
    const out = []
    for (const s0 of p.trajectoire) {
      const s = { ...s0, _n: n }
      const f = faitParEtape.get(s.id)
      const tr = traduire(s)
      const e = { id: s.id, operation: s.op, fait: f ? f.id : null, ...tr }
      if (tr.transport === 'topic') {
        const r = ROUTES[s.op]
        e.attendu = f
          ? { topic: r.topic[1], cle: tr.commande.cle, en_tetes: { [EN_TETE_KAFKA_CORRELATION]: s.id }, valeur: f.attendu }
          : null
      } else {
        e.attendu = f ? { statut: statutDe(s.op, f.attendu), corps: f.attendu } : null
      }
      e.messages = messagesAttendus(s, f, n)
      out.push(e)
    }
    return {
      schema: 'bench.platform-net.flows/1',
      periode: pnn(n),
      $comment: [
        `Trajectoire principale de F-PLATFORM, periode P${n} (${p.source}), traduite par la correspondance.`,
        "Les etapes sont jouees dans l'ordre P1 -> P24 sur UN SEUL etat. attendu : le fait gele de l'etape (null sans fait),",
        "statut HTTP derive du fait ; corps et valeurs compares comme les faits F-PLATFORM (champs listes presents et egaux",
        "en profondeur, tableaux dans le meme ordre). messages : par topic d'evenement actif, la liste exacte des messages",
        "que l'etape doit publier (cle, valeur comparee comme un fait), [] pour aucun, null si l'etape n'a pas de fait.",
      ],
      etapes: out,
    }
  }

  /* ───────────────────────────────────────────────────────── ecriture */

  const fichiersSortie = new Map()
  fichiersSortie.set('correspondance.json', ecrireJson(correspondance))
  fichiersSortie.set('topics.json', ecrireJson(topics))
  for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
    fichiersSortie.set(`contracts/${pnn(n)}.openapi.json`, ecrireJson(contrat(n)))
    fichiersSortie.set(`flows/${pnn(n)}.json`, ecrireJson(flux(n)))
  }

  const comptes = {}
  let totalFaits = 0
  let totalEtapes = 0
  for (let n = 1; n <= NOMBRE_DE_PERIODES; n += 1) {
    const a = actives(n)
    const f = JSON.parse(fichiersSortie.get(`flows/${pnn(n)}.json`)).etapes
    const nf = f.filter((e) => e.fait !== null).length
    totalFaits += nf
    totalEtapes += f.length
    comptes[pnn(n)] = {
      operations: a.length,
      routes_http: a.filter((op) => ROUTES[op].http).length,
      routes_topic: a.filter((op) => ROUTES[op].topic).length,
      topics: topicsActifs(n).length,
      etapes: f.length,
      faits: nf,
    }
  }
  const manifest = {
    schema: 'bench.platform-net.reference-manifest/1',
    tache: 'T92',
    adr: 'docs/adr/ADR-027-experience-f-platform-net-telemetrie-hook.md',
    $comment: [
      'Racine gelee F-PLATFORM-NET (ADR-027 decision 1, carte T92). DONNEES SEULEMENT, produites par',
      `${SELF} (zone ACCEPTANCE) a partir des seules racines gelees de F-PLATFORM.`,
      'Chaque fichier de la racine autre que MANIFEST.json est liste ci-dessous avec son empreinte.',
    ],
    generateur: { chemin: SELF, commande: `node ${SELF} --out acceptance/reference-platform-net` },
    sources: fichiers.map((f) => ({ chemin: f.rel, sha256: f.sha256, octets: f.octets })),
    comptes: { periodes: comptes, etapes: totalEtapes, faits: totalFaits, operations: ops.length, topics: TOPICS.length },
    files: [...fichiersSortie.entries()]
      .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
      .map(([chemin, contenu]) => ({ path: chemin, sha256: sha256(Buffer.from(contenu, 'utf8')), bytes: Buffer.byteLength(contenu, 'utf8') })),
  }
  fichiersSortie.set('MANIFEST.json', ecrireJson(manifest))
  return fichiersSortie
}

/* ═══════════════════════════════════════════════════════════════════ main */

const i = process.argv.indexOf('--out')
if (i < 0 || !process.argv[i + 1]) {
  process.stderr.write(`usage : node ${SELF} --out <dossier>\n`)
  process.exit(2)
}
const out = resolve(process.argv[i + 1])
if (out === REPO || `${REPO}/`.startsWith(`${out}/`) || out === resolve(REPO, 'acceptance')) {
  process.stderr.write(`refus : --out ${out} engloberait le depot\n`)
  process.exit(2)
}
const fichiers = generer()
if (existsSync(out)) rmSync(out, { recursive: true, force: true })
for (const [rel, contenu] of fichiers) {
  const f = join(out, rel)
  mkdirSync(dirname(f), { recursive: true })
  writeFileSync(f, contenu)
}
process.stdout.write(`${JSON.stringify({ ecrit: out, fichiers: fichiers.size })}\n`)
