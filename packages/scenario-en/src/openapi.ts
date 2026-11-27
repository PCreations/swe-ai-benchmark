// English OpenAPI contract of a period: the frozen contract with its textual fields translated and nothing else
// changed (same keys, same order, same non-textual values, same JSON formatting).
import { assertPeriod, frozenContract, isObject, type Json } from './source.js'

/** Keys whose string value is prose, anywhere in the document. */
export const OPENAPI_TEXT_KEYS: readonly string[] = ['title', 'description', 'summary']
/** Keys whose string value is prose or a French word inside the `x-bench-topics` extension only. */
export const OPENAPI_TOPIC_TEXT_KEYS: readonly string[] = ['sens', 'role', 'cle', 'correlation-id', 'valeur']

const EXACT: Readonly<Record<string, string>> = {
  "Contrat REST de F-PLATFORM-NET (ADR-027, revision du 14/11/2026). Routes de cette periode seulement : toute autre route repond 404. Le service ecoute sur PORT et est pret quand GET /health repond 200 (hors contrat). Horloge : port d'horloge du service, X-Request-Time quand il est present. Topics : extension x-bench-topics.":
    'REST contract of F-PLATFORM-NET (ADR-027, revision of 2026-11-14). Routes of this period only: any other route answers 404. The service listens on PORT and is ready when GET /health answers 200 (outside the contract). Clock: clock port of the service, X-Request-Time when it is present. Topics: x-bench-topics extension.',
  "Succes : la reponse F-PLATFORM de l'operation.": 'Success: the F-PLATFORM response of the operation.',
  "Locataire ('default' si l'enveloppe n'en porte pas).": "Tenant ('default' if the envelope carries none).",
  "instant de la requete (champ at de l'enveloppe, RFC 3339), present dans chaque requete du banc ; facultatif pour le service, dont le port d'horloge rend sinon l'horloge systeme":
    'instant of the request (at field of the envelope, RFC 3339), present in every request of the bench; optional for the service, whose clock port otherwise returns the system clock',
  "identifiant de correlation de la requete ; chaque message publie par le service a cause de cette requete porte l'en-tete Kafka 'correlation-id' de meme valeur":
    "correlation identifier of the request; every message published by the service because of this request carries the Kafka header 'correlation-id' with the same value",
  "acteur de l'enveloppe (champ actor), present seulement si l'etape en porte un": 'actor of the envelope (actor field), present only if the step carries one',
  "version de l'enveloppe ('v1', 'v2', ou toute autre valeur a refuser), present seulement si l'etape en porte une":
    "version of the envelope ('v1', 'v2', or any other value, which is to be refused), present only if the step carries one",
  // x-bench-topics
  sortant: 'outgoing',
  entrant: 'incoming',
  evenement: 'event',
  commande: 'command',
  resultat: 'result',
  locataire: 'tenant',
  'identifiant de correlation de la commande': 'correlation identifier of the command',
  'celui de la commande': 'that of the command',
  "{ tenant, month, invoice_id, issued_at } : un message par facture emise, dans l'ordre de invoice_ids de la reponse ; issued_at = l'instant de l'operation (X-Request-Time) ; aucun message pour un refus":
    '{ tenant, month, invoice_id, issued_at }: one message per invoice issued, in the order of invoice_ids of the response; issued_at = the instant of the operation (X-Request-Time); no message for a refusal',
  "{ tenant, erased_at, member_id, invoice_ids, credit_note_ids, bookings_anonymized } : un message par effacement reussi ; erased_at = l'instant de l'operation (X-Request-Time) ; les autres champs sont ceux de la reponse (member_id = le pseudonyme, jamais l'identifiant efface) ; aucun message pour un refus":
    '{ tenant, erased_at, member_id, invoice_ids, credit_note_ids, bookings_anonymized }: one message per successful erasure; erased_at = the instant of the operation (X-Request-Time); the other fields are those of the response (member_id = the pseudonym, never the erased identifier); no message for a refusal',
  '{ at, tenant, actor?, version?, args: { import_id, rows } } (args en v2 : rows[].session_id, rows[].quantity)':
    '{ at, tenant, actor?, version?, args: { import_id, rows } } (args in v2: rows[].session_id, rows[].quantity)',
  'la reponse F-PLATFORM de import_bookings (P20.R2) : { ok: true, import_id, total, accepted, confirmed, waiting, duplicates, rejected } ou un refus':
    'the F-PLATFORM response of import_bookings (P20.R2): { ok: true, import_id, total, accepted, confirmed, waiting, duplicates, rejected } or a refusal',
  '{ at, tenant, actor?, version?, args: { import_id, rows } }': '{ at, tenant, actor?, version?, args: { import_id, rows } }',
  'la reponse F-PLATFORM de import_reservations (P24.R2 : forme v2)': 'the F-PLATFORM response of import_reservations (P24.R2: v2 form)',
}

const PATTERNS: readonly (readonly [RegExp, string])[] = [
  [/^F-PLATFORM-NET — contrat de la periode (P\d{2})$/u, 'F-PLATFORM-NET — contract of period $1'],
  [/^Refus : ([A-Z_, ]+)\.$/u, 'Refusal: $1.'],
  [/^Identifiant de la ressource : l'argument (\w+)\.$/u, 'Identifier of the resource: the argument $1.'],
  [/^Identifiant de la ressource : l'argument (\w+) sous X-Api-Version v2, (\w+) sinon\.$/u, 'Identifier of the resource: the argument $1 under X-Api-Version v2, $2 otherwise.'],
  [/^Operation F-PLATFORM (\w+)$/u, 'F-PLATFORM operation $1'],
  [/^Operation F-PLATFORM (\w+), sans identifiant naturel \(forme collection de sa route\)$/u, 'F-PLATFORM operation $1, without a natural identifier (collection form of its route)'],
  [/^celui de la requete (\w+)$/u, 'that of the $1 request'],
]

/** English of one textual value of a frozen contract. Throws on a string it has no translation for. */
export function translateContractText(french: string): string {
  const exact = EXACT[french]
  if (exact !== undefined) return exact
  for (const [re, to] of PATTERNS) if (re.test(french)) return french.replace(re, to)
  throw new Error(`scenario-en: no English translation for the contract text ${JSON.stringify(french)}`)
}

function translate(v: unknown, key: string, inTopics: boolean): unknown {
  if (Array.isArray(v)) return v.map((x) => translate(x, key, inTopics))
  if (isObject(v)) {
    const out: Json = {}
    for (const [k, x] of Object.entries(v)) out[k] = translate(x, k, inTopics || k === 'x-bench-topics')
    return out
  }
  if (typeof v === 'string' && (OPENAPI_TEXT_KEYS.includes(key) || (inTopics && OPENAPI_TOPIC_TEXT_KEYS.includes(key)))) return translateContractText(v)
  return v
}

export interface OpenapiEnOptions {
  /**
   * Step key ('T07'...) to show instead of the period. With it, `info.title` and `info.version` name the request
   * instead of the period and `info.description` no longer says "this period": the document then carries no period
   * number of the scenario. `info.version` is the only non-textual value this option changes.
   */
  readonly label?: string
}

/**
 * The contract of period `n` in English: structurally identical to the frozen contract (same keys in the same
 * order, same values) except for the textual fields `OPENAPI_TEXT_KEYS` and, inside `x-bench-topics`,
 * `OPENAPI_TOPIC_TEXT_KEYS`, which are translated. Returns a fresh object.
 */
export function openapiEn(n: number, options: OpenapiEnOptions = {}): Json {
  const doc = translate(frozenContract(assertPeriod(n)), '', false) as Json
  if (options.label !== undefined) {
    const info = doc['info']
    if (isObject(info)) {
      info['title'] = `F-PLATFORM-NET — contract in force at request ${options.label}`
      info['version'] = options.label
      if (typeof info['description'] === 'string') info['description'] = info['description'].replace('Routes of this period only', 'Routes in force only')
    }
  }
  return doc
}

/** `openapiEn` serialised like the frozen file and like `docs/api.yaml` of the bench: JSON, two-space indentation. */
export function openapiEnText(n: number, options: OpenapiEnOptions = {}): string {
  return `${JSON.stringify(openapiEn(n, options), null, 2)}\n`
}
