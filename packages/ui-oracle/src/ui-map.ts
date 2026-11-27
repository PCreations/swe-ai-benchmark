// ─────────────────────────────────────────────────────────────────────────────
// @bench/ui-oracle — la CARTE D'INTERFACE (docs/sans-filet/conception.md).
//
// Une donnée unique, fonction de (période 1..24, révision 0..3), dont dérivent
// le document `docs/ui.md` (doc.ts), le pilote Playwright (driver.ts) et
// l'interface de référence (acceptance/reference-ui, qui lit `uiMap(...)` en
// JSON). Ce fichier porte deux couches :
//
//   1. la couche SÉMANTIQUE (indépendante de la révision) : quelles opérations
//      ont un écran, leurs arguments, les champs de leur réponse, leurs formats
//      logiques, la période d'entrée de chaque élément ;
//   2. la couche de RÉVISION : libellés, navigation (liens à plat ou sections à
//      onglets), emplacement des actions, formulaires en étapes, formats
//      d'affichage, messages d'erreur, colonnes des tableaux.
//
// `uiMap(n, r)` RÉSOUT les deux en une carte entièrement explicite : tout ce
// que lisent le pilote et l'interface de référence y est écrit en toutes
// lettres (aucune règle implicite à rejouer côté lecteur).
//
// L'existence d'une opération à une période vient de la correspondance gelée
// (acceptance/reference-platform-net/correspondance.json) : une opération
// absente du contrat de la période n'a pas d'écran, quelle que soit la
// révision. Les deux opérations sur topic n'ont jamais d'écran.
// ─────────────────────────────────────────────────────────────────────────────
import * as fs from 'node:fs'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'

export const UI_MAP_SCHEMA = 'bench.sans-filet.ui-map/1'
export const UI_PERIOD_COUNT = 24
export const UI_REVISION_COUNT = 4
export const UI_V2_PERIOD = 24

export type UiFormat =
  | 'texte'
  | 'entier'
  | 'montant'
  | 'taux'
  | 'pourcent'
  | 'instant'
  | 'instant_local'
  | 'date'
  | 'mois'
  | 'booleen'
  | `enum:${string}`
  | `liste:${'texte' | 'entier'}`

export type UiInputType = 'texte' | 'entier' | 'choix' | 'montant' | 'taux'

export interface UiField {
  readonly label: string
  /** Nom de l'argument de l'opération (sous le nom de la version de la vue). */
  readonly arg: string
  readonly type: UiInputType
  readonly required: boolean
  /** `choix` : valeurs envoyées et libellés affichés. */
  readonly options?: ReadonlyArray<{ readonly value: string; readonly label: string }>
  /** L'argument est l'identifiant du chemin de la route (il n'est pas dans le corps). */
  readonly inPath?: boolean
  /** Indication de saisie (format attendu), affichée sous le champ. */
  readonly hint?: string
}

export interface UiResultField {
  readonly label: string
  /** Chemin dans la réponse (ou dans la ligne, pour une colonne), séparé par des points. */
  readonly path: string
  readonly format: UiFormat
  /** `montant` : devise fixe, ou chemin (frère dans le même objet) qui la donne. */
  readonly currency?: string
  readonly currencyFrom?: string
}

export interface UiResultTable {
  /** Nom accessible du tableau. Tableau enfant : `{clé}` est remplacé par la valeur de `parent.key`. */
  readonly name: string
  /** Chemin du tableau dans la réponse (ou dans la ligne parente). */
  readonly path: string
  /** Liste de scalaires : une seule colonne, dont `path` vaut ''. */
  readonly scalar: boolean
  readonly columns: readonly UiResultField[]
  /** Tableau enfant : un tableau par élément de `parent.path`, nommé par sa clé. */
  readonly parent?: { readonly path: string; readonly key: string }
}

export interface UiResult {
  readonly fields: readonly UiResultField[]
  readonly tables: readonly UiResultTable[]
}

export interface UiAccessStep {
  readonly role: 'link' | 'tab'
  readonly name: string
}

export interface UiPage {
  readonly id: string
  /** Titre de la page (`role=heading`, niveau 1). */
  readonly title: string
  /** Route de la page, sous /app/. */
  readonly route: string
  /** Clics depuis l'accueil, dans l'ordre. */
  readonly access: readonly UiAccessStep[]
  /** Sélection de la ressource de la page : champ, bouton, route de la ressource. */
  readonly target?: { readonly arg: string; readonly label: string; readonly button: string; readonly form: string; readonly route: string }
  /** Vue de détail de la ressource sélectionnée. */
  readonly detail?: { readonly op: string; readonly region: string; readonly result: UiResult }
}

export interface UiFormStep {
  readonly fields: readonly UiField[]
  /** Bouton qui mène à l'étape suivante (absent sur la dernière). */
  readonly next?: string
}

export interface UiOperation {
  readonly op: string
  readonly page: string
  /** `detail` : l'opération EST la vue de détail de la page (lecture par sélection) ; `form` : un formulaire. */
  readonly kind: 'detail' | 'form'
  readonly http: { readonly method: string; readonly path: string; readonly success: number }
  /** Identifiant du chemin : pris de la ressource sélectionnée (`cible`) ou d'un champ du formulaire (`champ`). */
  readonly identifier?: { readonly arg: string; readonly param: string; readonly from: 'cible' | 'champ' }
  readonly form?: { readonly name: string; readonly steps: readonly UiFormStep[]; readonly submit: string }
  readonly confirm?: { readonly title: string; readonly confirm: string; readonly cancel: string }
  /** Titre du résultat en cas de succès (`role=heading` dans la région de résultat). */
  readonly success?: string
  readonly result: UiResult
  /** Après un succès, la vue de détail de la page doit être à jour sans rechargement. */
  readonly refreshesDetail: boolean
}

export interface UiView {
  /** Version du contrat de la vue : null avant P24 (aucun en-tête X-Api-Version). */
  readonly version: 'v1' | 'v2' | null
  readonly pages: readonly UiPage[]
  readonly operations: readonly UiOperation[]
}

export interface UiFormats {
  readonly instant: 'long' | 'court' | 'iso'
  readonly montant: 'symbole' | 'code'
  readonly pourcent: 'fixe' | 'court'
  readonly booleen: readonly [string, string]
  readonly nul: string
  readonly vide: string
}

export interface UiMap {
  readonly schema: typeof UI_MAP_SCHEMA
  readonly period: number
  readonly revision: number
  readonly base: '/app/'
  readonly home: { readonly title: string }
  readonly notFound: { readonly title: string }
  readonly navigation: { readonly name: string; readonly tabs: string | null }
  readonly context: {
    readonly name: string
    readonly tenant?: { readonly label: string }
    readonly actor?: { readonly label: string }
    readonly version?: { readonly label: string; readonly options: readonly string[] }
  }
  readonly outcome: { readonly status: string; readonly alert: string; readonly detailAlert: string }
  readonly formats: UiFormats
  readonly enums: Readonly<Record<string, Readonly<Record<string, string>>>>
  readonly errors: Readonly<Record<string, string>>
  readonly errorUnknown: string
  readonly views: readonly UiView[]
}

/* ═══════════════════════════════════════════════ la correspondance gelée */

interface Corr {
  readonly operation: string
  readonly entre: number
  readonly transport: string
  readonly methode?: string
  readonly chemin?: string
  readonly succes?: number
  readonly identifiant: { readonly parametre: string; readonly v1: string; readonly v2: string } | null
}

function repoRoot(): string {
  // src/ ou dist/ (ou tout autre dossier de sortie de même profondeur) : packages/ui-oracle/<x>/ui-map.js
  return path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..')
}

let corrCache: ReadonlyMap<string, Corr> | null = null
function correspondance(): ReadonlyMap<string, Corr> {
  if (corrCache !== null) return corrCache
  const file = path.join(repoRoot(), 'acceptance', 'reference-platform-net', 'correspondance.json')
  const brut = JSON.parse(fs.readFileSync(file, 'utf8')) as { operations: Array<Record<string, unknown>> }
  const m = new Map<string, Corr>()
  for (const o of brut.operations) {
    const id = o['identifiant'] as Corr['identifiant']
    m.set(String(o['operation']), {
      operation: String(o['operation']),
      entre: Number(String(o['entre']).replace(/^P/u, '')),
      transport: String(o['transport']),
      ...(typeof o['methode'] === 'string' ? { methode: o['methode'] } : {}),
      ...(typeof o['chemin'] === 'string' ? { chemin: o['chemin'] } : {}),
      ...(typeof o['succes'] === 'number' ? { succes: o['succes'] } : {}),
      identifiant: id ?? null,
    })
  }
  corrCache = m
  return m
}

/** Opérations HTTP du contrat de la période (celles qui ont un écran). */
export function uiOperationsAt(period: number): string[] {
  return [...correspondance().values()].filter((o) => o.transport === 'http' && o.entre <= period).map((o) => o.operation)
}

/** Opérations sur topic : aucune n'a d'écran. */
export function uiTopicOperations(): string[] {
  return [...correspondance().values()].filter((o) => o.transport !== 'http').map((o) => o.operation)
}

/* ═══════════════════════════════════════════════════════════ v1 <-> v2 */

export const UI_V2_OPERATIONS: Readonly<Record<string, string>> = {
  reserve: 'create_reservation',
  cancel: 'cancel_reservation',
  get_booking: 'get_reservation',
  get_slot: 'get_session',
  create_slot: 'create_session',
  transfer_booking: 'transfer_reservation',
  exchange_bookings: 'exchange_reservations',
}
export const UI_V2_KEYS: Readonly<Record<string, string>> = {
  booking_id: 'reservation_id',
  slot_id: 'session_id',
  slot_ids: 'session_ids',
  seats: 'quantity',
  with_booking_id: 'with_reservation_id',
}
const v2Path = (p: string): string =>
  p
    .split('.')
    .map((k) => UI_V2_KEYS[k] ?? k)
    .join('.')

/* ═══════════════════════════════════════════════════════════ libellés */

/** Un libellé par révision : une case absente reprend la révision précédente. */
type Lbl = string | readonly [string, (string | null)?, (string | null)?, (string | null)?]
const at = (l: Lbl, r: number): string => {
  if (typeof l === 'string') return l
  for (let i = r; i >= 0; i -= 1) {
    const v = l[i]
    if (typeof v === 'string') return v
  }
  return l[0]
}

/** Libellés des clés de réponse et d'argument (clé v1, ou chemin complet quand le contexte compte). */
const KEYS: Readonly<Record<string, Lbl>> = {
  slot_id: 'Créneau',
  session_id: ['Séance', 'Séance', 'Séance', 'Séance'],
  booking_id: ['Réservation', 'Réservation', 'N° de réservation'],
  reservation_id: ['Réservation', 'Réservation', 'N° de réservation'],
  member_id: ['Membre', 'Adhérent'],
  tenant_id: ['Locataire', 'Organisation'],
  series_id: ['Série', 'Récurrence'],
  request_id: ['Référence de demande', 'Référence'],
  owner_id: ['Propriétaire', 'Responsable'],
  capacity: ['Capacité', 'Jauge'],
  starts_at: ['Début', 'Commence le'],
  booked: ['Places prises', 'Places réservées'],
  available: ['Places disponibles', 'Places restantes'],
  waiting: ["File d'attente", "Liste d'attente"],
  local_starts_at: ['Début (heure du site)', 'Commence le (heure locale)'],
  numbered: ['Places numérotées', 'Placement numéroté'],
  free_seats: ['Places libres', 'Numéros libres'],
  overbook_limit: ['Plafond de surréservation', 'Jauge maximale'],
  closed: ['Fermé', 'Clôturé'],
  status: ['Statut', 'État'],
  position: ['Rang dans la file', "Rang d'attente"],
  seats: ['Places', 'Nombre de places'],
  quantity: ['Quantité', 'Quantité'],
  amount_cents: ['Montant', 'Montant dû'],
  paid_credits_cents: ['Payé en crédits', 'Réglé en crédits'],
  paid_card_cents: ['Payé par carte', 'Réglé par carte'],
  no_show: ['Absence', 'Absent'],
  seat_numbers: ['Numéros de place', 'Places attribuées'],
  price_currency: ['Devise du prix', 'Devise du tarif'],
  original_amount_cents: ["Montant d'origine", 'Montant en devise'],
  rate_micro: ['Taux de change', 'Taux appliqué'],
  'origin.tenant_id': ["Locataire d'origine", "Organisation d'origine"],
  'origin.booking_id': ["Réservation d'origine", "Réservation d'origine"],
  payer_member_id: ['Payeur', 'Payé par'],
  transfers: ['Transferts', 'Cessions'],
  from_member_id: ['De', 'Cédant'],
  to_member_id: ['À', 'Bénéficiaire'],
  'transfers.at': ['Date', 'Cédée le'],
  fee_cents: ['Frais', 'Frais de dossier'],
  'fee.credits_cents': ['Frais en crédits', 'Frais réglés en crédits'],
  'fee.card_cents': ['Frais par carte', 'Frais réglés par carte'],
  promoted: ['Réservations promues', 'Réservations confirmées depuis la file'],
  refunded_cents: ['Remboursé', 'Montant remboursé'],
  'refund.credits_cents': ['Remboursé en crédits', 'Remboursement en crédits'],
  'refund.card_cents': ['Remboursé sur carte', 'Remboursement sur carte'],
  refund_rate_bp: ['Taux de remboursement', 'Part remboursée'],
  credit_note_id: ['Avoir', "N° d'avoir"],
  role: ['Rôle', 'Profil'],
  tier: ['Niveau', 'Statut de fidélité'],
  balance_cents: ['Solde', 'Solde de crédits'],
  lots: ['Lots de crédits', 'Crédits par échéance'],
  acquired_at: ['Acquis le', 'Crédité le'],
  expires_at: ['Expire le', 'Valable jusqu’au'],
  remaining_cents: ['Reste', 'Restant'],
  credited_cents: ['Crédité', 'Montant crédité'],
  currency: 'Devise',
  timezone: ['Fuseau horaire', 'Fuseau du site'],
  absences_30d: ['Absences sur 30 jours', 'Absences (30 jours)'],
  suspended_until: ["Suspendu jusqu'au", 'Suspension jusqu’au'],
  assignments: ['Attributions', 'Plan de salle'],
  expired: ['Réservations expirées', "Demandes en attente expirées"],
  bumped: ['Réservations évincées', 'Réservations déplacées'],
  compensation_cents: ['Compensation', 'Dédommagement'],
  month: ['Mois', 'Période'],
  invoice_ids: ['Factures', 'Factures émises'],
  invoice_id: ['Facture', 'N° de facture'],
  invoices: ['Factures', 'Factures'],
  lines: ['Lignes de la facture {clé}', 'Détail de la facture {clé}'],
  'lines.type': ['Type', 'Nature'],
  charges_cents: ['Charges', 'Achats'],
  refunds_cents: ['Remboursements', 'Remboursements'],
  total_cents: ['Total', 'Total facturé'],
  card_cents: ['Carte', 'Par carte'],
  credits_used_cents: ['Crédits utilisés', 'Crédits consommés'],
  top_ups_cents: ['Rechargements', 'Recharges'],
  compensations_cents: ['Compensations', 'Dédommagements'],
  credit_notes_credits_cents: ['Avoirs en crédits', 'Avoirs crédités'],
  opening_balance_cents: ["Solde d'ouverture", 'Solde initial'],
  closing_balance_cents: ['Solde de clôture', 'Solde final'],
  wallet_refunds_cents: ['Remboursements de portefeuille', 'Crédits remboursés'],
  expired_cents: ['Crédits expirés', 'Crédits périmés'],
  credit_notes: ['Avoirs', 'Avoirs'],
  reason: ['Motif', 'Raison'],
  issued_at: ['Émis le', "Date d'émission"],
  credits_cents: ['En crédits', 'Part en crédits'],
  'credit_notes.card_cents': ['Sur carte', 'Part sur carte'],
  date: 'Date',
  price_cents: ['Prix', 'Tarif'],
  adjusted: ['Réservations ajustées', 'Réservations recalculées'],
  source_tenant_id: ['Locataire absorbé', 'Organisation absorbée'],
  renamed: ['Identifiants renommés', 'Renommages'],
  kind: ['Nature', 'Type'],
  from: ['Ancien', 'Ancien identifiant'],
  to: ['Nouveau', 'Nouvel identifiant'],
  merged_members: ['Membres fusionnés', 'Adhérents fusionnés'],
  added_members: ['Membres ajoutés', 'Adhérents ajoutés'],
  credit_note_ids: ['Avoirs', 'Avoirs conservés'],
  bookings_anonymized: ['Réservations anonymisées', 'Réservations anonymisées'],
  total: ['Total', 'Nombre de lignes'],
  page: 'Page',
  page_size: ['Taille de page', 'Lignes par page'],
  pages: ['Pages', 'Nombre de pages'],
  sum_net_cents: ['Somme nette', 'Total net'],
  rows: ['Lignes', 'Résultats'],
  credit_notes_cents: ['Avoirs', 'Total des avoirs'],
  net_cents: ['Net', 'Montant net'],
  fill_bp: ['Remplissage', "Taux d'occupation"],
  cancelled: ['Réservations annulées', 'Réservations annulées'],
  exchanged: ['Réservations échangées', 'Échange'],
  slot_ids: ['Créneaux', 'Créneaux'],
  session_ids: ['Séances', 'Séances'],
  // arguments seuls
  weekday: ['Jour de la semaine (1 = lundi … 7 = dimanche)', 'Jour ISO (1 à 7)'],
  start_time: ['Heure de début', 'Heure'],
  from_date: ['Du', 'Première date'],
  until_date: ['Au', 'Dernière date'],
  effective_from: ['Applicable à partir du', "Date d'effet"],
  with_booking_id: ['Réservation à échanger', 'Échanger avec'],
  with_reservation_id: ['Réservation à échanger', 'Échanger avec'],
  from_month: ['Du mois', 'Premier mois'],
  to_month: ['Au mois', 'Dernier mois'],
  'report.from': ['Du', 'À partir du'],
  'report.to': ['Au', "Jusqu'au"],
  sort: ['Tri', 'Trier par'],
  min_fill_bp: ['Remplissage minimal (points de base)', 'Occupation minimale (points de base)'],
  rate_micro_input: ['Taux', 'Taux de change'],
  amount_input: ['Montant', 'Montant à créditer'],
  'cancel.seats': ['Places à annuler', 'Nombre de places à annuler'],
  'cancel.quantity': ['Quantité à annuler', 'Quantité à annuler'],
}

const FORMATS: Readonly<Record<string, UiFormat>> = {
  capacity: 'entier',
  starts_at: 'instant',
  booked: 'entier',
  available: 'entier',
  local_starts_at: 'instant_local',
  numbered: 'booleen',
  overbook_limit: 'entier',
  closed: 'booleen',
  status: 'enum:statut',
  position: 'entier',
  seats: 'entier',
  quantity: 'entier',
  no_show: 'booleen',
  rate_micro: 'taux',
  at: 'instant',
  refund_rate_bp: 'pourcent',
  role: 'enum:role',
  tier: 'enum:niveau',
  acquired_at: 'instant',
  expires_at: 'instant',
  absences_30d: 'entier',
  suspended_until: 'instant',
  month: 'mois',
  type: 'enum:ligne',
  reason: 'enum:motif',
  issued_at: 'instant',
  date: 'date',
  kind: 'enum:nature',
  bookings_anonymized: 'entier',
  total: 'entier',
  page: 'entier',
  page_size: 'entier',
  pages: 'entier',
  fill_bp: 'pourcent',
  seat_numbers: 'liste:entier',
}
const formatOf = (leaf: string): UiFormat => FORMATS[leaf] ?? (leaf.endsWith('_cents') ? 'montant' : 'texte')

const ENUMS: Readonly<Record<string, Readonly<Record<string, Lbl>>>> = {
  statut: {
    confirmed: ['Confirmée', 'Confirmée', 'Validée'],
    waiting: ['En attente', 'En file', "Sur liste d'attente"],
    cancelled: ['Annulée', 'Annulée', 'Annulée'],
    bumped: ['Évincée', 'Déplacée'],
  },
  role: { admin: ['Administrateur', 'Gestionnaire'], staff: ['Personnel', 'Équipe'], member: ['Membre', 'Adhérent'] },
  niveau: { none: ['Aucun', 'Standard'], silver: ['Argent', 'Argent'], gold: ['Or', 'Or'] },
  ligne: {
    charge: ['Achat', 'Réservation'],
    refund: ['Remboursement', 'Remboursement'],
    top_up: ['Rechargement', 'Recharge'],
    adjustment: ['Ajustement', 'Régularisation'],
    wallet_refund: ['Remboursement de portefeuille', 'Crédits remboursés'],
    expiry: ['Expiration', 'Crédits périmés'],
    compensation: ['Compensation', 'Dédommagement'],
  },
  motif: { cancellation: ['Annulation', 'Annulation'], price_change: ['Changement de prix', 'Changement de tarif'] },
  nature: { slot: ['Créneau', 'Créneau'], series: ['Série', 'Récurrence'], pseudonym: ['Pseudonyme', 'Pseudonyme'] },
  fuseau: { UTC: 'UTC', 'Europe/Paris': ['Europe/Paris', 'Paris'] },
}

/** Messages d'erreur : [période d'entrée du code, libellé par révision]. */
const ERRORS: Readonly<Record<string, readonly [number, Lbl]>> = {
  INVALID_ARGUMENT: [1, ['Saisie invalide.', 'Les informations saisies ne sont pas valables.', null, 'Action impossible : saisie non valable.']],
  NOT_FOUND: [1, ['Élément introuvable.', "Cet élément n'existe pas.", null, 'Action impossible : élément inconnu.']],
  ALREADY_EXISTS: [1, ['Cet identifiant existe déjà.', 'Cet identifiant est déjà utilisé.', null, 'Action impossible : identifiant déjà pris.']],
  ALREADY_BOOKED: [1, ['Une réservation existe déjà pour ce membre.', 'Cet adhérent a déjà réservé ici.', null, 'Action impossible : réservation en double.']],
  ALREADY_CANCELLED: [1, ['Réservation déjà annulée.', 'Cette réservation a déjà été annulée.', null, 'Action impossible : réservation déjà annulée.']],
  FULL: [1, ['Complet.', "Il n'y a plus de place.", null, 'Action impossible : complet.']],
  SLOT_CLOSED: [1, ['Les réservations sont closes.', "Il n'est plus possible de réserver.", null, 'Action impossible : réservations closes.']],
  FORBIDDEN: [4, ['Action non autorisée.', "Vous n'avez pas le droit de faire cela.", null, 'Action impossible : droits insuffisants.']],
  GROUP_TOO_LARGE: [6, ['Groupe trop grand.', 'Trop de places demandées.', null, 'Action impossible : groupe trop grand.']],
  SUSPENDED: [10, ['Membre suspendu.', 'Cet adhérent est suspendu.', null, 'Action impossible : adhérent suspendu.']],
  ALREADY_CLOSED: [13, ['Déjà fermé.', 'La clôture a déjà été faite.', null, 'Action impossible : déjà clôturé.']],
  RATE_UNAVAILABLE: [15, ['Aucun taux de change disponible.', 'Taux de change manquant.', null, 'Action impossible : taux de change manquant.']],
  IDEMPOTENCY_CONFLICT: [21, ['Référence déjà utilisée pour une autre demande.', 'Cette référence a déjà servi.', null, 'Action impossible : référence déjà utilisée.']],
}
const ERROR_UNKNOWN: Lbl = ['Service indisponible.', 'Le service ne répond pas.', null, 'Action impossible : service indisponible.']

/* ═══════════════════════════════════════════ couche sémantique : pages */

interface PageDef {
  readonly id: string
  readonly from: number
  /** Révisions où la page existe. */
  readonly revs: readonly number[]
  /** Titre (v1, v2). */
  readonly title: Lbl
  readonly titleV2?: Lbl
  readonly seg: Lbl
  readonly segV2?: Lbl
  /** Section (révisions à onglets). */
  readonly section?: 'activite' | 'clients' | 'administration' | 'pilotage'
  readonly target?: string
  readonly detail?: { readonly op: string; readonly from: number; readonly region: Lbl; readonly regionV2?: Lbl; readonly revs?: readonly number[] }
}

const ALL = [0, 1, 2, 3] as const
const PAGES: readonly PageDef[] = [
  {
    id: 'creneaux',
    from: 1,
    revs: ALL,
    title: ['Créneaux', 'Planning'],
    titleV2: ['Séances', 'Programme'],
    seg: ['creneaux', 'planning'],
    segV2: ['seances', 'programme'],
    section: 'activite',
    target: 'slot_id',
    detail: { op: 'get_slot', from: 1, region: ['Fiche du créneau', 'Détail du créneau'], regionV2: ['Fiche de la séance', 'Détail de la séance'] },
  },
  {
    id: 'reservations',
    from: 1,
    revs: ALL,
    title: ['Réservations', 'Réservations'],
    seg: ['reservations', 'reservations'],
    section: 'activite',
    target: 'booking_id',
    detail: { op: 'get_booking', from: 1, region: ['Fiche de la réservation', 'Détail de la réservation'] },
  },
  {
    id: 'series',
    from: 5,
    revs: ALL,
    title: ['Séries', 'Récurrences'],
    seg: ['series', 'recurrences'],
    section: 'activite',
    target: 'series_id',
    detail: { op: 'list_occurrences', from: 5, region: ['Occurrences de la série', 'Occurrences de la récurrence'] },
  },
  {
    id: 'membres',
    from: 4,
    revs: ALL,
    title: ['Membres', 'Adhérents'],
    seg: ['membres', 'adherents'],
    section: 'clients',
    target: 'member_id',
    // Le portefeuille est la fiche du membre en R0 et R1 ; il a sa propre page ensuite.
    detail: { op: 'get_wallet', from: 8, region: ['Portefeuille du membre', "Portefeuille de l'adhérent"], revs: [0, 1] },
  },
  {
    id: 'portefeuilles',
    from: 8,
    revs: [2, 3],
    title: 'Portefeuilles',
    seg: 'portefeuilles',
    section: 'clients',
    target: 'member_id',
    detail: { op: 'get_wallet', from: 8, region: 'Portefeuille' },
  },
  {
    id: 'documents',
    from: 14,
    revs: [2, 3],
    title: 'Documents',
    seg: 'documents',
    section: 'clients',
    target: 'member_id',
    detail: { op: 'list_documents', from: 14, region: "Documents de l'adhérent" },
  },
  { id: 'locataires', from: 3, revs: ALL, title: ['Locataires', 'Organisations'], seg: ['locataires', 'organisations'], section: 'administration' },
  { id: 'facturation', from: 14, revs: ALL, title: ['Facturation', 'Factures'], seg: ['facturation', 'factures'], section: 'administration' },
  { id: 'devises', from: 15, revs: ALL, title: ['Devises', 'Taux de change'], seg: ['devises', 'taux-de-change'], section: 'administration' },
  { id: 'rapports', from: 19, revs: [0, 1], title: ['Rapports', 'Statistiques'], seg: ['rapports', 'statistiques'] },
  { id: 'occupation', from: 19, revs: [2, 3], title: 'Occupation', seg: 'occupation', section: 'pilotage' },
  { id: 'revenus', from: 19, revs: [2, 3], title: 'Revenus', seg: 'revenus', section: 'pilotage' },
]

const SECTIONS: Readonly<Record<string, { readonly title: Lbl; readonly seg: string }>> = {
  activite: { title: [' ', ' ', 'Activité', 'Agenda'], seg: 'activite' },
  clients: { title: [' ', ' ', 'Clients', 'Adhérents et comptes'], seg: 'clients' },
  administration: { title: [' ', ' ', 'Administration', 'Réglages'], seg: 'administration' },
  pilotage: { title: [' ', ' ', 'Pilotage', 'Tableaux de bord'], seg: 'pilotage' },
}
const tabbed = (r: number): boolean => r >= 2

/* ══════════════════════════════════════ couche sémantique : opérations */

interface FieldDef {
  readonly arg: string
  /** Clé de libellé si elle diffère de l'argument. */
  readonly key?: string
  readonly type?: UiInputType
  readonly required?: boolean
  readonly from?: number
  readonly options?: string
  readonly inPath?: boolean
  readonly hint?: string
  /** Étape du formulaire dans les révisions à étapes (0 par défaut). */
  readonly stage?: number
}

interface TableDef {
  readonly path: string
  readonly key?: string
  readonly from?: number
  /** Colonnes « chemin[@période] » ; absent : liste de scalaires. */
  readonly columns?: readonly string[]
  readonly scalar?: UiFormat
  readonly parent?: { readonly path: string; readonly key: string }
  /** R3 : colonnes sorties vers un second tableau (nom, colonnes). */
  readonly split?: { readonly name: string; readonly columns: readonly string[] }
}

interface OpDef {
  readonly op: string
  /** Page par révision (une case absente reprend la précédente). */
  readonly page: Lbl
  readonly kind?: 'detail'
  /** Formulaire : nom accessible, bouton d'envoi. */
  readonly form?: Lbl
  readonly formV2?: Lbl
  readonly submit?: Lbl
  readonly submitV2?: Lbl
  readonly success?: Lbl
  readonly successV2?: Lbl
  readonly fields?: readonly FieldDef[]
  /** Révisions où le formulaire est scindé en étapes (selon `stage` des champs). */
  readonly staged?: readonly number[]
  readonly confirm?: { readonly title: Lbl; readonly titleV2?: Lbl }
  /** Champs scalaires du résultat : « chemin[@période] », dans l'ordre d'affichage. */
  readonly scalars: readonly string[]
  readonly tables?: readonly TableDef[]
  /** Révisions où l'identifiant du chemin est un champ du formulaire (et non la ressource de la page). */
  readonly idAsField?: readonly number[]
  readonly noRefresh?: boolean
}

const BOOKING_SCALARS = [
  'booking_id',
  'member_id',
  'slot_id',
  'status',
  'position@2',
  'seats@6',
  'amount_cents@7',
  'paid_credits_cents@8',
  'paid_card_cents@8',
  'no_show@10',
  'price_currency@15',
  'original_amount_cents@15',
  'rate_micro@15',
  'origin.tenant_id@17',
  'origin.booking_id@17',
  'payer_member_id@23',
] as const
const BOOKING_TABLES: readonly TableDef[] = [
  { path: 'seat_numbers', from: 11, scalar: 'entier' },
  { path: 'transfers', from: 23, columns: ['from_member_id', 'to_member_id', 'at', 'fee_cents'] },
]
const WALLET_TABLES: readonly TableDef[] = [{ path: 'lots', from: 22, columns: ['acquired_at', 'expires_at', 'remaining_cents'] }]
const DOCUMENT_TABLES: readonly TableDef[] = [
  {
    path: 'invoices',
    columns: [
      'invoice_id',
      'member_id',
      'month',
      'charges_cents',
      'refunds_cents',
      'total_cents',
      'card_cents',
      'credits_used_cents',
      'top_ups_cents',
      'compensations_cents',
      'credit_notes_credits_cents',
      'wallet_refunds_cents@18',
      'expired_cents@22',
      'opening_balance_cents',
      'closing_balance_cents',
    ],
    split: { name: 'Soldes des factures', columns: ['invoice_id', 'opening_balance_cents', 'closing_balance_cents'] },
  },
  { path: 'lines', parent: { path: 'invoices', key: 'invoice_id' }, columns: ['type', 'booking_id', 'amount_cents'] },
  {
    path: 'credit_notes',
    columns: ['credit_note_id', 'invoice_id', 'member_id', 'booking_id', 'reason', 'month', 'issued_at', 'amount_cents', 'credits_cents', 'card_cents'],
  },
]

const OPS: readonly OpDef[] = [
  /* ── créneaux ── */
  {
    op: 'create_slot',
    page: 'creneaux',
    form: ['Nouveau créneau', 'Ajouter un créneau', null, 'Créer un créneau'],
    formV2: ['Nouvelle séance', 'Ajouter une séance', null, 'Créer une séance'],
    submit: ['Créer le créneau', 'Ajouter', null, 'Enregistrer le créneau'],
    submitV2: ['Créer la séance', 'Ajouter', null, 'Enregistrer la séance'],
    success: ['Créneau créé', 'Créneau ajouté'],
    successV2: ['Séance créée', 'Séance ajoutée'],
    fields: [
      { arg: 'slot_id', required: true },
      { arg: 'capacity', type: 'entier', required: true },
      { arg: 'starts_at', required: true, hint: 'AAAA-MM-JJTHH:MM:SSZ' },
    ],
    scalars: ['slot_id'],
  },
  {
    op: 'get_slot',
    page: 'creneaux',
    kind: 'detail',
    scalars: ['slot_id', 'capacity', 'starts_at', 'local_starts_at@9', 'booked', 'available', 'numbered@11', 'overbook_limit@13', 'closed@13'],
    tables: [
      { path: 'waiting', from: 2, scalar: 'texte' },
      { path: 'free_seats', from: 11, scalar: 'entier' },
    ],
  },
  {
    op: 'set_price',
    page: 'creneaux',
    form: ['Fixer le prix', 'Tarif du créneau', null, 'Tarif'],
    formV2: ['Fixer le prix', 'Tarif de la séance', null, 'Tarif'],
    submit: ['Enregistrer le prix', 'Appliquer le tarif'],
    success: ['Prix enregistré', 'Tarif appliqué'],
    fields: [
      { arg: 'price_cents', type: 'montant', required: true },
      { arg: 'currency', from: 15, hint: 'code ISO, par exemple EUR' },
    ],
    scalars: ['slot_id', 'price_cents', 'currency@15'],
  },
  {
    op: 'number_seats',
    page: 'creneaux',
    form: ['Numérotation des places', 'Placement numéroté'],
    submit: ['Numéroter les places', 'Activer le placement'],
    success: ['Places numérotées', 'Placement activé'],
    fields: [],
    scalars: ['slot_id'],
    tables: [{ path: 'assignments', columns: ['booking_id', 'seat_numbers'] }],
  },
  {
    op: 'close_slot',
    page: 'creneaux',
    form: ['Fermeture du créneau', 'Clôture du créneau'],
    formV2: ['Fermeture de la séance', 'Clôture de la séance'],
    submit: ['Fermer le créneau', 'Clôturer'],
    submitV2: ['Fermer la séance', 'Clôturer'],
    success: ['Créneau fermé', 'Créneau clôturé'],
    successV2: ['Séance fermée', 'Séance clôturée'],
    confirm: { title: ['Fermer ce créneau ?', 'Clôturer ce créneau ?'], titleV2: ['Fermer cette séance ?', 'Clôturer cette séance ?'] },
    fields: [],
    scalars: ['slot_id', 'compensation_cents'],
    tables: [
      { path: 'expired', scalar: 'texte' },
      { path: 'bumped', scalar: 'texte' },
    ],
  },
  {
    op: 'change_price',
    page: 'creneaux',
    form: ['Changer le prix', 'Révision du tarif'],
    submit: ['Programmer le changement de prix', 'Réviser le tarif'],
    success: ['Changement de prix enregistré', 'Tarif révisé'],
    fields: [
      { arg: 'price_cents', type: 'montant', required: true },
      { arg: 'effective_from', required: true, hint: 'AAAA-MM-JJTHH:MM:SSZ' },
    ],
    scalars: ['slot_id', 'price_cents'],
    tables: [{ path: 'adjusted', columns: ['booking_id', 'refunded_cents', 'refund.credits_cents', 'refund.card_cents', 'credit_note_id'] }],
  },
  /* ── réservations ── */
  {
    op: 'reserve',
    page: 'reservations',
    form: ['Nouvelle réservation', 'Réserver', null, 'Prendre une réservation'],
    submit: ['Réserver', 'Valider la réservation', null, 'Confirmer la réservation'],
    success: ['Réservation enregistrée', 'Demande prise en compte'],
    staged: [2],
    fields: [
      { arg: 'request_id', required: true, stage: 1 },
      { arg: 'member_id', required: true, stage: 0 },
      { arg: 'slot_id', required: true, stage: 0 },
      { arg: 'seats', type: 'entier', from: 6, stage: 1 },
    ],
    scalars: BOOKING_SCALARS,
    tables: BOOKING_TABLES,
    noRefresh: true,
  },
  { op: 'get_booking', page: 'reservations', kind: 'detail', scalars: BOOKING_SCALARS, tables: BOOKING_TABLES },
  {
    op: 'cancel',
    page: 'reservations',
    form: ['Annulation', 'Annuler la réservation'],
    submit: ['Annuler la réservation', 'Annuler', null, 'Lancer l’annulation'],
    success: ['Annulation enregistrée', 'Réservation annulée', null, 'Annulation effectuée'],
    confirm: { title: ['Annuler cette réservation ?', "Confirmer l'annulation ?", null, 'Annulation définitive'] },
    fields: [{ arg: 'seats', key: 'cancel.seats', type: 'entier', from: 8 }],
    scalars: ['booking_id', 'status', 'seats@8', 'refunded_cents@7', 'refund.credits_cents@8', 'refund.card_cents@8', 'refund_rate_bp@9', 'credit_note_id@14'],
    tables: [
      { path: 'promoted', from: 2, scalar: 'texte' },
      { path: 'seat_numbers', from: 11, scalar: 'entier' },
    ],
  },
  {
    op: 'mark_no_show',
    page: ['reservations', null, null, 'creneaux'],
    form: ['Absence', 'Signaler une absence', null, 'Absence à la séance'],
    submit: ["Signaler l'absence", 'Marquer absent'],
    success: ['Absence enregistrée', 'Absence signalée'],
    fields: [],
    idAsField: [3],
    scalars: ['booking_id', 'member_id', 'absences_30d', 'suspended_until'],
  },
  {
    op: 'transfer_booking',
    page: 'reservations',
    form: ['Transfert', 'Céder la réservation'],
    submit: ['Transférer la réservation', 'Céder'],
    success: ['Réservation transférée', 'Réservation cédée'],
    fields: [{ arg: 'to_member_id', required: true }],
    scalars: ['booking_id', 'member_id', 'fee_cents', 'fee.credits_cents', 'fee.card_cents'],
  },
  {
    op: 'exchange_bookings',
    page: 'reservations',
    form: ['Échange', 'Échanger deux réservations'],
    submit: ['Échanger les réservations', 'Échanger'],
    success: ['Réservations échangées', 'Échange effectué'],
    fields: [{ arg: 'with_booking_id', required: true }],
    scalars: [],
    tables: [{ path: 'exchanged', key: 'exchanged', columns: ['booking_id', 'member_id', 'fee_cents'] }],
  },
  /* ── séries ── */
  {
    op: 'create_recurring',
    page: 'series',
    form: ['Nouvelle série', 'Ajouter une récurrence'],
    submit: ['Créer la série', 'Ajouter la récurrence'],
    success: ['Série créée', 'Récurrence ajoutée'],
    staged: [2, 3],
    fields: [
      { arg: 'series_id', required: true, stage: 0 },
      { arg: 'weekday', type: 'entier', required: true, stage: 0 },
      { arg: 'start_time', required: true, stage: 0, hint: 'HH:MM' },
      { arg: 'capacity', type: 'entier', required: true, stage: 0 },
      { arg: 'from_date', required: true, stage: 1, hint: 'AAAA-MM-JJ' },
      { arg: 'until_date', required: true, stage: 1, hint: 'AAAA-MM-JJ' },
    ],
    scalars: ['series_id'],
    tables: [{ path: 'slot_ids', scalar: 'texte' }],
  },
  { op: 'list_occurrences', page: 'series', kind: 'detail', scalars: ['series_id'], tables: [{ path: 'slot_ids', scalar: 'texte' }] },
  {
    op: 'add_exception',
    page: 'series',
    form: ['Exception', 'Supprimer une date'],
    submit: ["Ajouter l'exception", 'Supprimer cette date'],
    success: ['Exception ajoutée', 'Date supprimée'],
    fields: [{ arg: 'date', required: true, hint: 'AAAA-MM-JJ' }],
    scalars: ['series_id', 'date'],
    tables: [{ path: 'cancelled', scalar: 'texte' }],
  },
  /* ── membres ── */
  {
    op: 'add_member',
    page: 'membres',
    form: ['Nouveau membre', 'Inscrire un adhérent'],
    submit: ['Ajouter le membre', 'Inscrire'],
    success: ['Membre enregistré', 'Adhérent inscrit'],
    fields: [
      { arg: 'member_id', required: true },
      { arg: 'role', type: 'choix', options: 'role', required: true },
    ],
    scalars: ['member_id', 'role'],
  },
  {
    op: 'set_tier',
    page: 'membres',
    form: ['Niveau du membre', 'Fidélité'],
    submit: ['Enregistrer le niveau', 'Changer le statut de fidélité'],
    success: ['Niveau enregistré', 'Statut de fidélité changé'],
    fields: [{ arg: 'tier', type: 'choix', options: 'niveau', required: true }],
    scalars: ['member_id', 'tier'],
    noRefresh: true,
  },
  {
    op: 'get_wallet',
    page: ['membres', null, 'portefeuilles'],
    kind: 'detail',
    scalars: ['member_id', 'balance_cents'],
    tables: WALLET_TABLES,
  },
  {
    op: 'top_up',
    page: ['membres', null, 'portefeuilles'],
    form: ['Rechargement', 'Recharger le portefeuille'],
    submit: ['Recharger', 'Créditer'],
    success: ['Portefeuille rechargé', 'Crédits ajoutés'],
    fields: [
      { arg: 'amount_cents', key: 'amount_input', type: 'montant', required: true },
      { arg: 'currency', from: 15, hint: 'code ISO, par exemple EUR' },
    ],
    scalars: ['member_id', 'balance_cents', 'credited_cents@15', 'currency@15', 'rate_micro@15', 'expires_at@22'],
  },
  {
    op: 'list_documents',
    page: ['membres', null, 'documents'],
    form: ['Documents', 'Pièces comptables'],
    submit: ['Afficher les documents', 'Voir les pièces'],
    success: ['Documents du membre', "Pièces de l'adhérent"],
    fields: [],
    scalars: ['member_id'],
    tables: DOCUMENT_TABLES,
    noRefresh: true,
  },
  {
    op: 'erase_member',
    page: 'membres',
    form: ['Effacement', 'Suppression des données'],
    submit: ['Effacer le membre', "Supprimer les données de l'adhérent"],
    success: ['Membre effacé', 'Données supprimées'],
    confirm: { title: ['Effacer définitivement ce membre ?', 'Supprimer définitivement ces données ?'] },
    fields: [],
    scalars: ['member_id', 'bookings_anonymized'],
    tables: [
      { path: 'invoice_ids', scalar: 'texte' },
      { path: 'credit_note_ids', scalar: 'texte' },
    ],
  },
  /* ── locataires ── */
  {
    op: 'create_tenant',
    page: 'locataires',
    form: ['Nouveau locataire', 'Ouvrir une organisation'],
    submit: ['Créer le locataire', "Ouvrir l'organisation"],
    success: ['Locataire créé', 'Organisation ouverte'],
    fields: [
      { arg: 'tenant_id', required: true },
      { arg: 'owner_id', required: true },
    ],
    scalars: ['tenant_id'],
  },
  {
    op: 'set_timezone',
    page: 'locataires',
    form: ['Fuseau horaire du site', 'Fuseau du site'],
    submit: ['Enregistrer le fuseau', 'Changer de fuseau'],
    success: ['Fuseau enregistré', 'Fuseau changé'],
    fields: [{ arg: 'timezone', type: 'choix', options: 'fuseau', required: true }],
    scalars: ['tenant_id', 'timezone'],
  },
  {
    op: 'merge_tenants',
    page: 'locataires',
    form: ['Fusion de locataires', "Absorber une organisation"],
    submit: ['Fusionner', 'Absorber'],
    success: ['Locataires fusionnés', 'Organisation absorbée'],
    confirm: { title: ['Fusionner ces locataires ?', 'Absorber cette organisation ?'] },
    fields: [{ arg: 'source_tenant_id', required: true }],
    scalars: ['tenant_id', 'source_tenant_id'],
    tables: [
      { path: 'renamed', columns: ['kind', 'from', 'to'] },
      { path: 'merged_members', scalar: 'texte' },
      { path: 'added_members', scalar: 'texte' },
    ],
  },
  /* ── facturation, devises ── */
  {
    op: 'issue_invoices',
    page: 'facturation',
    form: ['Émission des factures', 'Facturer un mois'],
    submit: ['Émettre les factures', 'Facturer'],
    success: ['Factures émises', 'Mois facturé'],
    fields: [{ arg: 'month', required: true, hint: 'AAAA-MM' }],
    scalars: ['month'],
    tables: [{ path: 'invoice_ids', scalar: 'texte' }],
  },
  {
    op: 'set_rate',
    page: 'devises',
    form: ['Taux de change', 'Publier un taux'],
    submit: ['Enregistrer le taux', 'Publier'],
    success: ['Taux enregistré', 'Taux publié'],
    fields: [
      { arg: 'currency', required: true, inPath: true, hint: 'code ISO, par exemple USD' },
      { arg: 'date', required: true, hint: 'AAAA-MM-JJ' },
      { arg: 'rate_micro', key: 'rate_micro_input', type: 'taux', required: true },
    ],
    scalars: ['currency', 'date', 'rate_micro'],
  },
  /* ── rapports ── */
  {
    op: 'report_occupancy',
    page: ['rapports', null, 'occupation'],
    form: ["Rapport d'occupation", 'Occupation des créneaux'],
    submit: ["Afficher l'occupation", "Calculer l'occupation"],
    success: ['Occupation', 'Occupation calculée'],
    fields: [
      { arg: 'from', key: 'report.from', required: true, hint: 'AAAA-MM-JJTHH:MM:SSZ' },
      { arg: 'to', key: 'report.to', required: true, hint: 'AAAA-MM-JJTHH:MM:SSZ' },
      { arg: 'sort' },
      { arg: 'min_fill_bp', type: 'entier' },
      { arg: 'page', type: 'entier' },
      { arg: 'page_size', type: 'entier' },
    ],
    scalars: ['total', 'page', 'page_size', 'pages'],
    tables: [{ path: 'rows', columns: ['slot_id', 'starts_at', 'capacity', 'booked', 'fill_bp'] }],
  },
  {
    op: 'report_revenue',
    page: ['rapports', null, 'revenus'],
    form: ['Rapport de revenus', 'Revenus facturés'],
    submit: ['Afficher les revenus', 'Calculer les revenus'],
    success: ['Revenus', 'Revenus calculés'],
    fields: [
      { arg: 'from_month', required: true, hint: 'AAAA-MM' },
      { arg: 'to_month', required: true, hint: 'AAAA-MM' },
      { arg: 'member_id' },
      { arg: 'sort' },
      { arg: 'page_size', type: 'entier' },
      { arg: 'page', type: 'entier' },
    ],
    scalars: ['total', 'page', 'page_size', 'pages', 'sum_net_cents'],
    tables: [{ path: 'rows', columns: ['invoice_id', 'month', 'member_id', 'total_cents', 'credit_notes_cents', 'net_cents'] }],
  },
]

/* ═══════════════════════════════════════════════════════ la résolution */

const split = (s: string): [string, number] => {
  const i = s.indexOf('@')
  return i < 0 ? [s, 1] : [s.slice(0, i), Number(s.slice(i + 1))]
}

function keyLabel(pathV1: string, ctx: string | null, r: number, v2: boolean): string {
  const leafV1 = pathV1.split('.').pop() as string
  const leaf = v2 ? (UI_V2_KEYS[leafV1] ?? leafV1) : leafV1
  const candidates: string[] = []
  if (ctx !== null) candidates.push(`${ctx}.${leafV1}`)
  if (pathV1.includes('.')) candidates.push(pathV1)
  if (leaf !== leafV1) candidates.push(leaf)
  candidates.push(leafV1)
  for (const c of candidates) {
    const l = KEYS[c]
    if (l !== undefined) return at(l, r)
  }
  return leaf
}

function resultField(spec: string, ctx: string | null, n: number, r: number, v2: boolean): UiResultField | null {
  const [p, from] = split(spec)
  if (from > n) return null
  const leaf = p.split('.').pop() as string
  const format = formatOf(leaf)
  const out: { label: string; path: string; format: UiFormat; currency?: string; currencyFrom?: string } = {
    label: keyLabel(p, ctx, r, v2),
    path: v2 ? v2Path(p) : p,
    format,
  }
  if (format === 'montant') {
    if (leaf === 'original_amount_cents') out.currencyFrom = 'price_currency'
    else if (leaf === 'price_cents') out.currencyFrom = 'currency'
    out.currency = 'EUR'
  }
  return out
}

function resolveResult(def: Pick<OpDef, 'scalars' | 'tables'>, n: number, r: number, v2: boolean): UiResult {
  const fields = def.scalars.map((s) => resultField(s, null, n, r, v2)).filter((x): x is UiResultField => x !== null)
  const tables: UiResultTable[] = []
  for (const t of def.tables ?? []) {
    if ((t.from ?? 1) > n) continue
    const p = v2 ? v2Path(t.path) : t.path
    const name = keyLabel(t.key ?? t.path, null, r, v2)
    if (t.scalar !== undefined) {
      tables.push({ name, path: p, scalar: true, columns: [{ label: singular(name), path: '', format: t.scalar }] })
      continue
    }
    let cols = (t.columns ?? []).map((c) => resultField(c, t.path, n, r, v2)).filter((x): x is UiResultField => x !== null)
    // R1 et suivantes : l'ordre des colonnes change (identifiant d'abord, puis montants avant le reste).
    if (r >= 1) cols = reorder(cols)
    const parent = t.parent !== undefined ? { path: v2 ? v2Path(t.parent.path) : t.parent.path, key: v2 ? v2Path(t.parent.key) : t.parent.key } : undefined
    if (r >= 3 && t.split !== undefined) {
      const moved = new Set(t.split.columns.slice(1))
      const keyCol = t.split.columns[0] as string
      const second = cols.filter((c) => c.path === keyCol || moved.has(c.path))
      tables.push({ name, path: p, scalar: false, columns: cols.filter((c) => !moved.has(c.path)), ...(parent ? { parent } : {}) })
      tables.push({ name: t.split.name, path: p, scalar: false, columns: second, ...(parent ? { parent } : {}) })
      continue
    }
    tables.push({ name, path: p, scalar: false, columns: cols, ...(parent ? { parent } : {}) })
  }
  return { fields, tables }
}

/** R1+ : la première colonne reste, les colonnes de montant passent juste après, le reste suit dans l'ordre. */
function reorder(cols: UiResultField[]): UiResultField[] {
  const [first, ...rest] = cols
  if (first === undefined) return cols
  return [first, ...rest.filter((c) => c.format === 'montant'), ...rest.filter((c) => c.format !== 'montant')]
}

function singular(name: string): string {
  const table: Record<string, string> = {
    "File d'attente": 'Réservation',
    "Liste d'attente": 'Réservation',
    'Places libres': 'Place',
    'Numéros libres': 'Place',
    'Numéros de place': 'Place',
    'Places attribuées': 'Place',
    Créneaux: 'Créneau',
    Séances: 'Séance',
    Factures: 'Facture',
    'Factures émises': 'Facture',
    Avoirs: 'Avoir',
    'Avoirs conservés': 'Avoir',
    'Membres fusionnés': 'Membre',
    'Membres ajoutés': 'Membre',
    'Adhérents fusionnés': 'Adhérent',
    'Adhérents ajoutés': 'Adhérent',
  }
  return table[name] ?? 'Réservation'
}

function enumsAt(r: number): Record<string, Record<string, string>> {
  const out: Record<string, Record<string, string>> = {}
  for (const [nom, valeurs] of Object.entries(ENUMS)) {
    const t: Record<string, string> = {}
    for (const [v, l] of Object.entries(valeurs)) t[v] = at(l, r)
    out[nom] = t
  }
  return out
}

function formatsAt(r: number): UiFormats {
  return {
    instant: r === 0 ? 'long' : r === 3 ? 'iso' : 'court',
    montant: r >= 2 ? 'code' : 'symbole',
    pourcent: r >= 3 ? 'court' : 'fixe',
    booleen: r === 0 ? ['oui', 'non'] : ['Oui', 'Non'],
    nul: r >= 2 ? 'non renseigné' : '—',
    vide: r >= 1 ? 'néant' : 'aucun',
  }
}

const TARGET_BUTTON: Lbl = ['Afficher', 'Consulter', null, 'Ouvrir']
const TARGET_FORM: Lbl = ['Recherche', 'Accès direct', null, 'Ouvrir une fiche']
const CONFIRM: Lbl = ['Confirmer', 'Oui, continuer', null, 'Valider']
const CANCEL: Lbl = ['Abandonner', 'Non, revenir', null, 'Fermer']
const NEXT: Lbl = 'Suivant'

function pageOf(def: OpDef, r: number): string {
  return at(def.page, r)
}

function resolveView(n: number, r: number, version: 'v1' | 'v2' | null): UiView {
  const v2 = version === 'v2'
  const corr = correspondance()
  const pages: UiPage[] = []
  const defs = PAGES.filter((p) => p.from <= n && p.revs.includes(r))
  for (const p of defs) {
    const seg = at(v2 && p.segV2 !== undefined ? p.segV2 : p.seg, r)
    const title = at(v2 && p.titleV2 !== undefined ? p.titleV2 : p.title, r)
    const sec = tabbed(r) && p.section !== undefined ? SECTIONS[p.section] : undefined
    const route = sec !== undefined ? `/app/${sec.seg}/${seg}` : `/app/${seg}`
    const access: UiAccessStep[] = sec !== undefined ? [{ role: 'link', name: at(sec.title, r) }, { role: 'tab', name: title }] : [{ role: 'link', name: title }]
    const out: {
      id: string
      title: string
      route: string
      access: UiAccessStep[]
      target?: UiPage['target']
      detail?: UiPage['detail']
    } = { id: p.id, title, route, access }
    if (p.target !== undefined) {
      const arg = v2 ? (UI_V2_KEYS[p.target] ?? p.target) : p.target
      out.target = { arg, label: keyLabel(p.target, null, r, v2), button: at(TARGET_BUTTON, r), form: at(TARGET_FORM, r), route: `${route}/{${arg}}` }
      const d = p.detail
      if (d !== undefined && d.from <= n && (d.revs === undefined || d.revs.includes(r))) {
        const opDef = OPS.find((o) => o.op === d.op) as OpDef
        out.detail = {
          op: v2 ? (UI_V2_OPERATIONS[d.op] ?? d.op) : d.op,
          region: at(v2 && d.regionV2 !== undefined ? d.regionV2 : d.region, r),
          result: resolveResult(opDef, n, r, v2),
        }
      }
    }
    pages.push(out)
  }
  const operations: UiOperation[] = []
  for (const def of OPS) {
    const c = corr.get(def.op)
    if (c === undefined || c.entre > n) continue
    const pageId = pageOf(def, r)
    const page = pages.find((p) => p.id === pageId)
    if (page === undefined) continue
    const opName = v2 ? (UI_V2_OPERATIONS[def.op] ?? def.op) : def.op
    const cv = corr.get(opName) as Corr
    const result = resolveResult(def, n, r, v2)
    const http = { method: cv.methode ?? 'POST', path: cv.chemin ?? '', success: cv.succes ?? 200 }
    const idName = cv.identifiant === null ? null : v2 ? cv.identifiant.v2 : cv.identifiant.v1
    // list_documents est la vue de détail de sa page dans les révisions où elle a sa propre page.
    const isDetail = def.kind === 'detail' || page.detail?.op === opName
    if (isDetail) {
      if (page.detail === undefined || page.detail.op !== opName) continue
      operations.push({
        op: opName,
        page: pageId,
        kind: 'detail',
        http,
        ...(idName !== null && cv.identifiant !== null ? { identifier: { arg: idName, param: cv.identifiant.parametre, from: 'cible' as const } } : {}),
        result,
        refreshesDetail: false,
      })
      continue
    }
    const idField = (def.idAsField ?? []).includes(r)
    const fieldDefs: FieldDef[] = [...(def.fields ?? [])].filter((f) => (f.from ?? 1) <= n)
    if (idField && idName !== null) fieldDefs.unshift({ arg: v2 ? 'booking_id' : 'booking_id', required: true, inPath: true })
    const fields: Array<UiField & { stage: number }> = fieldDefs.map((f) => {
      const arg = v2 ? (UI_V2_KEYS[f.arg] ?? f.arg) : f.arg
      const keyV1 = f.key ?? f.arg
      const key = v2 && f.key !== undefined ? f.key.replace(/seats$/u, 'quantity') : keyV1
      const o: { label: string; arg: string; type: UiInputType; required: boolean; options?: UiField['options']; inPath?: boolean; hint?: string; stage: number } = {
        label: f.key !== undefined ? at(KEYS[key] ?? KEYS[keyV1] ?? keyV1, r) : keyLabel(f.arg, null, r, v2),
        arg,
        type: f.type ?? 'texte',
        required: f.required === true,
        stage: f.stage ?? 0,
      }
      if (f.options !== undefined) o.options = Object.entries(ENUMS[f.options] ?? {}).map(([value, l]) => ({ value, label: at(l, r) }))
      if (f.inPath === true) o.inPath = true
      if (f.type === 'montant') o.hint = 'en unités, avec une virgule et deux décimales, par exemple 12,50'
      else if (f.type === 'taux') o.hint = 'avec une virgule et six décimales, par exemple 1,196336'
      else if (f.hint !== undefined) o.hint = f.hint
      return o
    })
    const staged = (def.staged ?? []).includes(r)
    const strip = (f: UiField & { stage: number }): UiField => {
      const { stage: _s, ...rest } = f
      return rest
    }
    const steps: UiFormStep[] = staged
      ? [
          { fields: fields.filter((f) => f.stage === 0).map(strip), next: at(NEXT, r) },
          { fields: fields.filter((f) => f.stage !== 0).map(strip) },
        ]
      : [{ fields: fields.map(strip) }]
    const lbl = (a: Lbl | undefined, b: Lbl | undefined): string => at((v2 && b !== undefined ? b : a) as Lbl, r)
    let identifier: UiOperation['identifier']
    if (cv.identifiant !== null && idName !== null) {
      const pathField = fields.find((f) => f.inPath === true)
      identifier = pathField !== undefined ? { arg: pathField.arg, param: cv.identifiant.parametre, from: 'champ' } : { arg: idName, param: cv.identifiant.parametre, from: 'cible' }
    }
    const usesTarget = identifier?.from === 'cible'
    operations.push({
      op: opName,
      page: pageId,
      kind: 'form',
      http,
      ...(identifier !== undefined ? { identifier } : {}),
      form: { name: lbl(def.form, def.formV2), steps, submit: lbl(def.submit, def.submitV2) },
      ...(def.confirm !== undefined ? { confirm: { title: lbl(def.confirm.title, def.confirm.titleV2), confirm: at(CONFIRM, r), cancel: at(CANCEL, r) } } : {}),
      success: lbl(def.success, def.successV2),
      result,
      refreshesDetail: usesTarget && page.detail !== undefined && def.noRefresh !== true,
    })
  }
  return { version, pages, operations }
}

const mapCache = new Map<string, UiMap>()

/** La carte d'interface résolue de (période, révision). */
export function uiMap(period: number, revision = 0): UiMap {
  if (!Number.isInteger(period) || period < 1 || period > UI_PERIOD_COUNT) throw new Error(`carte d'interface : période ${String(period)} hors de 1..${String(UI_PERIOD_COUNT)}`)
  if (!Number.isInteger(revision) || revision < 0 || revision >= UI_REVISION_COUNT) throw new Error(`carte d'interface : révision ${String(revision)} hors de 0..${String(UI_REVISION_COUNT - 1)}`)
  const cle = `${String(period)}|${String(revision)}`
  const deja = mapCache.get(cle)
  if (deja !== undefined) return deja
  const n = period
  const r = revision
  const errors: Record<string, string> = {}
  for (const [code, [from, l]] of Object.entries(ERRORS)) if (from <= n) errors[code] = at(l, r)
  const context: { name: string; tenant?: { label: string }; actor?: { label: string }; version?: { label: string; options: string[] } } = {
    name: at(['Contexte de session', 'Session', null, 'Espace de travail'], r),
  }
  if (n >= 3) context.tenant = { label: at(['Locataire', 'Organisation'], r) }
  if (n >= 4) context.actor = { label: at(['Acteur', 'Utilisateur', null, 'Connecté en tant que'], r) }
  if (n >= UI_V2_PERIOD) context.version = { label: at(['Version du contrat', 'Vocabulaire'], r), options: ['v1', 'v2'] }
  const m: UiMap = {
    schema: UI_MAP_SCHEMA,
    period: n,
    revision: r,
    base: '/app/',
    home: { title: at(['Accueil', 'Tableau de bord'], r) },
    notFound: { title: at(['Page introuvable', "Cette page n'existe pas"], r) },
    navigation: { name: at(['Navigation principale', 'Menu'], r), tabs: tabbed(r) ? at([' ', ' ', 'Rubriques', 'Vues'], r) : null },
    context,
    outcome: {
      status: at(['Résultat', 'Confirmation', null, 'Compte rendu'], r),
      alert: at(['Erreur', 'Refus', null, 'Échec'], r),
      detailAlert: at(['Fiche indisponible', 'Consultation impossible'], r),
    },
    formats: formatsAt(r),
    enums: enumsAt(r),
    errors,
    errorUnknown: at(ERROR_UNKNOWN, r),
    views: n >= UI_V2_PERIOD ? [resolveView(n, r, 'v1'), resolveView(n, r, 'v2')] : [resolveView(n, r, null)],
  }
  mapCache.set(cle, m)
  return m
}

/** La vue qui sert une étape : v2 quand la période porte les versions et que l'étape dit 'v2'. */
export function uiViewFor(map: UiMap, version: string | undefined): UiView {
  if (map.views.length === 1) return map.views[0] as UiView
  return (version === 'v2' ? map.views[1] : map.views[0]) as UiView
}

/**
 * Les écrans qu'une période N'A PAS : pour chaque opération HTTP absente du
 * contrat de la période, la page (route) où elle apparaît à sa période
 * d'entrée dans la même révision, et ce qui l'offrirait : le bouton d'envoi
 * de son formulaire, ou la région de sa vue de détail.
 */
export interface UiRetiredScreen {
  readonly op: string
  readonly version: 'v1' | 'v2' | null
  readonly route: string
  readonly pageTitle: string
  readonly button: string | null
  readonly region: string | null
}
export function uiRetiredScreens(period: number, revision = 0): UiRetiredScreen[] {
  const out: UiRetiredScreen[] = []
  for (const c of correspondance().values()) {
    if (c.transport !== 'http' || c.entre <= period) continue
    const plusTard = uiMap(c.entre, revision)
    for (const v of plusTard.views) {
      const o = v.operations.find((x) => x.op === c.operation)
      if (o === undefined) continue
      const page = v.pages.find((p) => p.id === o.page) as UiPage
      out.push({
        op: c.operation,
        version: v.version,
        route: page.route,
        pageTitle: page.title,
        button: o.kind === 'form' ? (o.form?.submit ?? null) : null,
        region: o.kind === 'detail' ? (page.detail?.region ?? null) : null,
      })
    }
  }
  return out
}
