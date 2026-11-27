// ─────────────────────────────────────────────────────────────────────────────
// @bench/ui-oracle — the UI MAP (docs/sans-filet/conception.md).
//
// One piece of data, a function of (period 1..24, revision 0..3), from which
// three things derive: the `docs/ui.md` document (doc.ts), the Playwright
// driver (driver.ts) and the reference UI (acceptance/reference-ui, which
// reads `uiMap(...)` as JSON). This file has two layers:
//
//   1. the SEMANTIC layer (revision independent): which operations have a
//      screen, their arguments, the fields of their response, their logical
//      formats, the period at which each element enters;
//   2. the REVISION layer: labels, navigation (flat links or tabbed sections),
//      where actions live, multi-step forms, display formats, error messages,
//      table columns.
//
// `uiMap(n, r)` RESOLVES both into a fully explicit map: everything the driver
// and the reference UI read is spelled out (no implicit rule to replay on the
// reader's side).
//
// Whether an operation exists at a period comes from the frozen transport
// table (acceptance/reference-platform-net/correspondance.json): an operation
// that is not in the period's contract has no screen, whatever the revision.
// The two topic operations never have a screen.
// ─────────────────────────────────────────────────────────────────────────────
import * as fs from 'node:fs'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'

export const UI_MAP_SCHEMA = 'bench.sans-filet.ui-map/1'
export const UI_PERIOD_COUNT = 24
export const UI_REVISION_COUNT = 4
export const UI_V2_PERIOD = 24

export type UiFormat =
  | 'text'
  | 'integer'
  | 'money'
  | 'rate'
  | 'percent'
  | 'instant'
  | 'local_instant'
  | 'date'
  | 'month'
  | 'boolean'
  | `enum:${string}`
  | `list:${'text' | 'integer'}`

export type UiInputType = 'text' | 'integer' | 'choice' | 'money' | 'rate'

export interface UiField {
  readonly label: string
  /** Name of the operation argument (under the name of the view's version). */
  readonly arg: string
  readonly type: UiInputType
  readonly required: boolean
  /** `choice`: values sent and labels shown. */
  readonly options?: ReadonlyArray<{ readonly value: string; readonly label: string }>
  /** The argument is the path identifier of the route (it is not in the body). */
  readonly inPath?: boolean
  /** Input hint (expected format), shown under the field. */
  readonly hint?: string
}

export interface UiResultField {
  readonly label: string
  /** Path in the response (or in the row, for a column), dot separated. */
  readonly path: string
  readonly format: UiFormat
  /** `money`: fixed currency, or path (sibling in the same object) that gives it. */
  readonly currency?: string
  readonly currencyFrom?: string
}

export interface UiResultTable {
  /** Accessible name of the table. Child table: `{key}` is replaced by the value of `parent.key`. */
  readonly name: string
  /** Path of the array in the response (or in the parent row). */
  readonly path: string
  /** List of scalars: a single column whose `path` is ''. */
  readonly scalar: boolean
  readonly columns: readonly UiResultField[]
  /** Child table: one table per element of `parent.path`, named by its key. */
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
  /** Page title (`role=heading`, level 1). */
  readonly title: string
  /** Page route, under /app/. */
  readonly route: string
  /** Clicks from the home page, in order. */
  readonly access: readonly UiAccessStep[]
  /** Selection of the page's resource: field, button, route of the resource. */
  readonly target?: { readonly arg: string; readonly label: string; readonly button: string; readonly form: string; readonly route: string }
  /** Detail view of the selected resource. */
  readonly detail?: { readonly op: string; readonly region: string; readonly result: UiResult }
}

export interface UiFormStep {
  readonly fields: readonly UiField[]
  /** Button that leads to the next step (absent on the last one). */
  readonly next?: string
}

export interface UiOperation {
  readonly op: string
  readonly page: string
  /** `detail`: the operation IS the detail view of the page (read by selection); `form`: a form. */
  readonly kind: 'detail' | 'form'
  readonly http: { readonly method: string; readonly path: string; readonly success: number }
  /** Path identifier: taken from the selected resource (`target`) or from a form field (`field`). */
  readonly identifier?: { readonly arg: string; readonly param: string; readonly from: 'target' | 'field' }
  readonly form?: { readonly name: string; readonly steps: readonly UiFormStep[]; readonly submit: string }
  readonly confirm?: { readonly title: string; readonly confirm: string; readonly cancel: string }
  /** Title of the result on success (`role=heading` inside the result region). */
  readonly success?: string
  readonly result: UiResult
  /** After a success, the detail view of the page must be up to date without a reload. */
  readonly refreshesDetail: boolean
}

export interface UiView {
  /** Contract version of the view: null before P24 (no X-Api-Version header). */
  readonly version: 'v1' | 'v2' | null
  readonly pages: readonly UiPage[]
  readonly operations: readonly UiOperation[]
}

export interface UiFormats {
  readonly instant: 'long' | 'short' | 'iso'
  readonly money: 'symbol' | 'code'
  readonly percent: 'fixed' | 'short'
  readonly boolean: readonly [string, string]
  readonly nullText: string
  readonly emptyList: string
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

/* ═══════════════════════════════════════════════ the frozen transport table */

interface Transport {
  readonly operation: string
  readonly enters: number
  readonly transport: string
  readonly method?: string
  readonly path?: string
  readonly success?: number
  readonly identifier: { readonly parametre: string; readonly v1: string; readonly v2: string } | null
}

function repoRoot(): string {
  // src/ or dist/ (or any output folder of the same depth): packages/ui-oracle/<x>/ui-map.js
  return path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..')
}

let transportCache: ReadonlyMap<string, Transport> | null = null
function transportTable(): ReadonlyMap<string, Transport> {
  if (transportCache !== null) return transportCache
  const file = path.join(repoRoot(), 'acceptance', 'reference-platform-net', 'correspondance.json')
  const raw = JSON.parse(fs.readFileSync(file, 'utf8')) as { operations: Array<Record<string, unknown>> }
  const m = new Map<string, Transport>()
  for (const o of raw.operations) {
    const id = o['identifiant'] as Transport['identifier']
    m.set(String(o['operation']), {
      operation: String(o['operation']),
      enters: Number(String(o['entre']).replace(/^P/u, '')),
      transport: String(o['transport']),
      ...(typeof o['methode'] === 'string' ? { method: o['methode'] } : {}),
      ...(typeof o['chemin'] === 'string' ? { path: o['chemin'] } : {}),
      ...(typeof o['succes'] === 'number' ? { success: o['succes'] } : {}),
      identifier: id ?? null,
    })
  }
  transportCache = m
  return m
}

/** HTTP operations of the period's contract (those that have a screen). */
export function uiOperationsAt(period: number): string[] {
  return [...transportTable().values()].filter((o) => o.transport === 'http' && o.enters <= period).map((o) => o.operation)
}

/** Topic operations: none has a screen. */
export function uiTopicOperations(): string[] {
  return [...transportTable().values()].filter((o) => o.transport !== 'http').map((o) => o.operation)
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

/* ═══════════════════════════════════════════════════════════ labels */

/** One label per revision: a missing cell takes the previous revision's. */
type Lbl = string | readonly [string, (string | null)?, (string | null)?, (string | null)?]
const at = (l: Lbl, r: number): string => {
  if (typeof l === 'string') return l
  for (let i = r; i >= 0; i -= 1) {
    const v = l[i]
    if (typeof v === 'string') return v
  }
  return l[0]
}

/** Labels of response and argument keys (v1 key, or full path when the context matters). */
const KEYS: Readonly<Record<string, Lbl>> = {
  slot_id: 'Slot',
  session_id: 'Session',
  booking_id: ['Booking', 'Booking', 'Booking no.'],
  reservation_id: ['Reservation', 'Reservation', 'Reservation no.'],
  member_id: ['Member', 'Customer'],
  tenant_id: ['Tenant', 'Organization'],
  series_id: ['Series', 'Recurrence'],
  request_id: ['Request reference', 'Reference'],
  owner_id: ['Owner', 'Account owner'],
  capacity: ['Capacity', 'Seats offered'],
  starts_at: ['Starts', 'Start time'],
  booked: ['Seats taken', 'Seats booked'],
  available: ['Seats available', 'Seats left'],
  waiting: ['Waiting list', 'Queue'],
  local_starts_at: ['Starts (site time)', 'Start time (local)'],
  numbered: ['Numbered seats', 'Assigned seating'],
  free_seats: ['Free seats', 'Free seat numbers'],
  overbook_limit: ['Overbooking limit', 'Maximum bookings'],
  closed: ['Closed', 'Finalized'],
  status: ['Status', 'State'],
  position: ['Waiting position', 'Queue position'],
  seats: ['Seats', 'Number of seats'],
  quantity: 'Quantity',
  amount_cents: ['Amount', 'Amount due'],
  paid_credits_cents: ['Paid with credits', 'Settled with credits'],
  paid_card_cents: ['Paid by card', 'Settled by card'],
  no_show: ['No-show', 'Absent'],
  seat_numbers: ['Seat numbers', 'Assigned seats'],
  price_currency: ['Price currency', 'Rate currency'],
  original_amount_cents: ['Original amount', 'Amount in currency'],
  rate_micro: ['Exchange rate', 'Rate applied'],
  'origin.tenant_id': ['Origin tenant', 'Origin organization'],
  'origin.booking_id': ['Origin booking', 'Original booking'],
  'origin.reservation_id': ['Origin reservation', 'Original reservation'],
  payer_member_id: ['Payer', 'Paid by'],
  transfers: ['Transfers', 'Handovers'],
  from_member_id: ['From', 'Given by'],
  to_member_id: ['To', 'Recipient'],
  'transfers.at': ['Date', 'Handed over on'],
  fee_cents: ['Fee', 'Handling fee'],
  'fee.credits_cents': ['Fee in credits', 'Fee settled with credits'],
  'fee.card_cents': ['Fee by card', 'Fee settled by card'],
  promoted: ['Promoted bookings', 'Bookings confirmed from the queue'],
  refunded_cents: ['Refunded', 'Refund amount'],
  'refund.credits_cents': ['Refunded as credits', 'Refund in credits'],
  'refund.card_cents': ['Refunded to card', 'Refund to card'],
  refund_rate_bp: ['Refund rate', 'Share refunded'],
  credit_note_id: ['Credit note', 'Credit note no.'],
  role: ['Role', 'Profile'],
  tier: ['Tier', 'Loyalty status'],
  balance_cents: ['Balance', 'Credit balance'],
  lots: ['Credit lots', 'Credits by expiry'],
  acquired_at: ['Acquired', 'Credited on'],
  expires_at: ['Expires', 'Valid until'],
  remaining_cents: ['Remaining', 'Left'],
  credited_cents: ['Credited', 'Amount credited'],
  currency: 'Currency',
  timezone: ['Time zone', 'Site time zone'],
  absences_30d: ['No-shows in 30 days', 'Absences (30 days)'],
  suspended_until: ['Suspended until', 'Suspension ends'],
  assignments: ['Assignments', 'Seating plan'],
  expired: ['Expired bookings', 'Expired waiting requests'],
  bumped: ['Bumped bookings', 'Displaced bookings'],
  compensation_cents: ['Compensation', 'Goodwill credit'],
  month: ['Month', 'Period'],
  invoice_ids: ['Invoices', 'Invoices issued'],
  invoice_id: ['Invoice', 'Invoice no.'],
  invoices: 'Invoices',
  lines: ['Lines of invoice {key}', 'Details of invoice {key}'],
  'lines.type': ['Type', 'Kind'],
  charges_cents: ['Charges', 'Purchases'],
  refunds_cents: 'Refunds',
  total_cents: ['Total', 'Total invoiced'],
  card_cents: ['Card', 'By card'],
  credits_used_cents: ['Credits used', 'Credits spent'],
  top_ups_cents: ['Top-ups', 'Credits bought'],
  compensations_cents: ['Compensations', 'Goodwill credits'],
  credit_notes_credits_cents: ['Credit notes in credits', 'Credit notes credited'],
  opening_balance_cents: ['Opening balance', 'Starting balance'],
  closing_balance_cents: ['Closing balance', 'Ending balance'],
  wallet_refunds_cents: ['Wallet refunds', 'Credits refunded'],
  expired_cents: ['Expired credits', 'Lapsed credits'],
  credit_notes: 'Credit notes',
  reason: ['Reason', 'Cause'],
  issued_at: ['Issued', 'Issue date'],
  credits_cents: ['In credits', 'Credits share'],
  'credit_notes.card_cents': ['To card', 'Card share'],
  date: 'Date',
  price_cents: ['Price', 'Rate'],
  adjusted: ['Adjusted bookings', 'Recalculated bookings'],
  source_tenant_id: ['Absorbed tenant', 'Absorbed organization'],
  renamed: ['Renamed identifiers', 'Renames'],
  kind: ['Kind', 'Type'],
  from: ['Old', 'Old identifier'],
  to: ['New', 'New identifier'],
  merged_members: ['Merged members', 'Merged customers'],
  added_members: ['Added members', 'Added customers'],
  credit_note_ids: ['Credit notes', 'Credit notes kept'],
  bookings_anonymized: ['Anonymized bookings', 'Bookings anonymized'],
  total: ['Total', 'Row count'],
  page: 'Page',
  page_size: ['Page size', 'Rows per page'],
  pages: ['Pages', 'Page count'],
  sum_net_cents: ['Net sum', 'Net total'],
  rows: ['Rows', 'Results'],
  credit_notes_cents: ['Credit notes', 'Credit notes total'],
  net_cents: ['Net', 'Net amount'],
  fill_bp: ['Fill rate', 'Occupancy rate'],
  cancelled: ['Cancelled bookings', 'Bookings cancelled'],
  exchanged: ['Exchanged bookings', 'Swap'],
  slot_ids: 'Slots',
  session_ids: 'Sessions',
  // arguments only
  weekday: ['Weekday (1 = Monday … 7 = Sunday)', 'ISO weekday (1 to 7)'],
  start_time: ['Start time', 'Time'],
  from_date: ['From', 'First date'],
  until_date: ['Until', 'Last date'],
  effective_from: ['Effective from', 'Effective date'],
  with_booking_id: ['Booking to swap with', 'Swap with'],
  with_reservation_id: ['Reservation to swap with', 'Swap with'],
  from_month: ['From month', 'First month'],
  to_month: ['To month', 'Last month'],
  'report.from': ['From', 'Starting'],
  'report.to': ['To', 'Ending'],
  sort: ['Sort', 'Sort by'],
  min_fill_bp: ['Minimum fill rate (basis points)', 'Minimum occupancy (basis points)'],
  rate_micro_input: ['Rate', 'Exchange rate'],
  amount_input: ['Amount', 'Amount to credit'],
  'cancel.seats': ['Seats to cancel', 'Number of seats to cancel'],
  'cancel.quantity': 'Quantity to cancel',
}

const FORMATS: Readonly<Record<string, UiFormat>> = {
  capacity: 'integer',
  starts_at: 'instant',
  booked: 'integer',
  available: 'integer',
  local_starts_at: 'local_instant',
  numbered: 'boolean',
  overbook_limit: 'integer',
  closed: 'boolean',
  status: 'enum:status',
  position: 'integer',
  seats: 'integer',
  quantity: 'integer',
  no_show: 'boolean',
  rate_micro: 'rate',
  at: 'instant',
  refund_rate_bp: 'percent',
  role: 'enum:role',
  tier: 'enum:tier',
  acquired_at: 'instant',
  expires_at: 'instant',
  absences_30d: 'integer',
  suspended_until: 'instant',
  month: 'month',
  type: 'enum:line',
  reason: 'enum:reason',
  issued_at: 'instant',
  date: 'date',
  kind: 'enum:kind',
  bookings_anonymized: 'integer',
  total: 'integer',
  page: 'integer',
  page_size: 'integer',
  pages: 'integer',
  fill_bp: 'percent',
  seat_numbers: 'list:integer',
}
const formatOf = (leaf: string): UiFormat => FORMATS[leaf] ?? (leaf.endsWith('_cents') ? 'money' : 'text')

const ENUMS: Readonly<Record<string, Readonly<Record<string, Lbl>>>> = {
  status: {
    confirmed: ['Confirmed', 'Confirmed', 'Approved'],
    waiting: ['Waiting', 'Queued', 'On the waiting list'],
    cancelled: 'Cancelled',
    bumped: ['Bumped', 'Displaced'],
  },
  role: { admin: ['Administrator', 'Manager'], staff: ['Staff', 'Team'], member: ['Member', 'Customer'] },
  tier: { none: ['None', 'Standard'], silver: 'Silver', gold: 'Gold' },
  line: {
    charge: ['Charge', 'Booking'],
    refund: 'Refund',
    top_up: ['Top-up', 'Credit purchase'],
    adjustment: ['Adjustment', 'Correction'],
    wallet_refund: ['Wallet refund', 'Credits refunded'],
    expiry: ['Expiry', 'Lapsed credits'],
    compensation: ['Compensation', 'Goodwill credit'],
  },
  reason: { cancellation: 'Cancellation', price_change: ['Price change', 'Rate change'] },
  kind: { slot: 'Slot', series: ['Series', 'Recurrence'], pseudonym: 'Pseudonym' },
  timezone: { UTC: 'UTC', 'Europe/Paris': ['Europe/Paris', 'Paris'] },
}

/** Error messages: [period at which the code enters, label per revision]. */
const ERRORS: Readonly<Record<string, readonly [number, Lbl]>> = {
  INVALID_ARGUMENT: [1, ['Invalid input.', 'The information entered is not valid.', null, 'Action failed: input not valid.']],
  NOT_FOUND: [1, ['Not found.', 'This item does not exist.', null, 'Action failed: unknown item.']],
  ALREADY_EXISTS: [1, ['This identifier already exists.', 'This identifier is already in use.', null, 'Action failed: identifier already taken.']],
  ALREADY_BOOKED: [1, ['This member already has a booking here.', 'This customer has already booked here.', null, 'Action failed: duplicate booking.']],
  ALREADY_CANCELLED: [1, ['Booking already cancelled.', 'This booking has already been cancelled.', null, 'Action failed: booking already cancelled.']],
  FULL: [1, ['Full.', 'There are no seats left.', null, 'Action failed: full.']],
  SLOT_CLOSED: [1, ['Bookings are closed.', 'Booking is no longer possible.', null, 'Action failed: bookings closed.']],
  FORBIDDEN: [4, ['Action not allowed.', 'You are not allowed to do this.', null, 'Action failed: insufficient rights.']],
  GROUP_TOO_LARGE: [6, ['Group too large.', 'Too many seats requested.', null, 'Action failed: group too large.']],
  SUSPENDED: [10, ['Member suspended.', 'This customer is suspended.', null, 'Action failed: customer suspended.']],
  ALREADY_CLOSED: [13, ['Already closed.', 'This has already been finalized.', null, 'Action failed: already finalized.']],
  RATE_UNAVAILABLE: [15, ['No exchange rate available.', 'Exchange rate missing.', null, 'Action failed: exchange rate missing.']],
  IDEMPOTENCY_CONFLICT: [21, ['Reference already used for another request.', 'This reference has already been used.', null, 'Action failed: reference already used.']],
}
const ERROR_UNKNOWN: Lbl = ['Service unavailable.', 'The service is not responding.', null, 'Action failed: service unavailable.']

/* ═══════════════════════════════════════════ semantic layer: pages */

interface PageDef {
  readonly id: string
  readonly from: number
  /** Revisions in which the page exists. */
  readonly revs: readonly number[]
  readonly title: Lbl
  readonly titleV2?: Lbl
  readonly seg: Lbl
  readonly segV2?: Lbl
  /** Section (tabbed revisions). */
  readonly section?: 'activity' | 'accounts' | 'administration' | 'insights'
  readonly target?: string
  readonly detail?: { readonly op: string; readonly from: number; readonly region: Lbl; readonly regionV2?: Lbl; readonly revs?: readonly number[] }
}

const ALL = [0, 1, 2, 3] as const
const PAGES: readonly PageDef[] = [
  {
    id: 'slots',
    from: 1,
    revs: ALL,
    title: ['Slots', 'Schedule'],
    titleV2: ['Sessions', 'Program'],
    seg: ['slots', 'schedule'],
    segV2: ['sessions', 'program'],
    section: 'activity',
    target: 'slot_id',
    detail: { op: 'get_slot', from: 1, region: ['Slot details', 'Slot overview'], regionV2: ['Session details', 'Session overview'] },
  },
  {
    id: 'bookings',
    from: 1,
    revs: ALL,
    title: 'Bookings',
    titleV2: 'Reservations',
    seg: 'bookings',
    segV2: 'reservations',
    section: 'activity',
    target: 'booking_id',
    detail: { op: 'get_booking', from: 1, region: ['Booking details', 'Booking overview'], regionV2: ['Reservation details', 'Reservation overview'] },
  },
  {
    id: 'series',
    from: 5,
    revs: ALL,
    title: ['Series', 'Recurrences'],
    seg: ['series', 'recurrences'],
    section: 'activity',
    target: 'series_id',
    detail: { op: 'list_occurrences', from: 5, region: ['Series occurrences', 'Recurrence occurrences'] },
  },
  {
    id: 'members',
    from: 4,
    revs: ALL,
    title: ['Members', 'Customers'],
    seg: ['members', 'customers'],
    section: 'accounts',
    target: 'member_id',
    // The wallet is the member's detail view in R0 and R1; it has its own page afterwards.
    detail: { op: 'get_wallet', from: 8, region: ['Member wallet', 'Customer wallet'], revs: [0, 1] },
  },
  { id: 'wallets', from: 8, revs: [2, 3], title: 'Wallets', seg: 'wallets', section: 'accounts', target: 'member_id', detail: { op: 'get_wallet', from: 8, region: 'Wallet' } },
  {
    id: 'documents',
    from: 14,
    revs: [2, 3],
    title: 'Documents',
    seg: 'documents',
    section: 'accounts',
    target: 'member_id',
    detail: { op: 'list_documents', from: 14, region: 'Customer documents' },
  },
  { id: 'tenants', from: 3, revs: ALL, title: ['Tenants', 'Organizations'], seg: ['tenants', 'organizations'], section: 'administration' },
  { id: 'invoicing', from: 14, revs: ALL, title: ['Invoicing', 'Billing'], seg: ['invoicing', 'billing'], section: 'administration' },
  { id: 'currencies', from: 15, revs: ALL, title: ['Currencies', 'Exchange rates'], seg: ['currencies', 'exchange-rates'], section: 'administration' },
  { id: 'reports', from: 19, revs: [0, 1], title: ['Reports', 'Statistics'], seg: ['reports', 'statistics'] },
  { id: 'occupancy', from: 19, revs: [2, 3], title: 'Occupancy', seg: 'occupancy', section: 'insights' },
  { id: 'revenue', from: 19, revs: [2, 3], title: 'Revenue', seg: 'revenue', section: 'insights' },
]

const SECTIONS: Readonly<Record<string, { readonly title: Lbl; readonly seg: string }>> = {
  activity: { title: [' ', ' ', 'Activity', 'Agenda'], seg: 'activity' },
  accounts: { title: [' ', ' ', 'Accounts', 'People'], seg: 'accounts' },
  administration: { title: [' ', ' ', 'Administration', 'Settings'], seg: 'administration' },
  insights: { title: [' ', ' ', 'Insights', 'Dashboards'], seg: 'insights' },
}
const tabbed = (r: number): boolean => r >= 2

/* ══════════════════════════════════════ semantic layer: operations */

interface FieldDef {
  readonly arg: string
  /** Label key when it differs from the argument. */
  readonly key?: string
  readonly type?: UiInputType
  readonly required?: boolean
  readonly from?: number
  readonly options?: string
  readonly inPath?: boolean
  readonly hint?: string
  /** Form step in the multi-step revisions (0 by default). */
  readonly stage?: number
}

interface TableDef {
  readonly path: string
  readonly key?: string
  readonly from?: number
  /** Columns "path[@period]"; absent: list of scalars. */
  readonly columns?: readonly string[]
  readonly scalar?: UiFormat
  /** Column header of a list of scalars. */
  readonly item?: Lbl
  readonly parent?: { readonly path: string; readonly key: string }
  /** R3: columns moved out to a second table (name, columns; the first one is the shared key). */
  readonly split?: { readonly name: string; readonly columns: readonly string[] }
}

interface OpDef {
  readonly op: string
  /** Page per revision (a missing cell takes the previous one). */
  readonly page: Lbl
  readonly kind?: 'detail'
  /** Form: accessible name, submit button. */
  readonly form?: Lbl
  readonly formV2?: Lbl
  readonly submit?: Lbl
  readonly submitV2?: Lbl
  readonly success?: Lbl
  readonly successV2?: Lbl
  readonly fields?: readonly FieldDef[]
  /** Revisions in which the form is split into steps (by the `stage` of its fields). */
  readonly staged?: readonly number[]
  readonly confirm?: { readonly title: Lbl; readonly titleV2?: Lbl }
  /** Scalar fields of the result: "path[@period]", in display order. */
  readonly scalars: readonly string[]
  readonly tables?: readonly TableDef[]
  /** Revisions in which the path identifier is a form field (not the page's resource). */
  readonly idAsField?: readonly number[]
  readonly noRefresh?: boolean
}

const BOOKING: Lbl = 'Booking'
const SEAT: Lbl = 'Seat'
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
  { path: 'seat_numbers', from: 11, scalar: 'integer', item: SEAT },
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
    split: { name: 'Invoice balances', columns: ['invoice_id', 'opening_balance_cents', 'closing_balance_cents'] },
  },
  { path: 'lines', parent: { path: 'invoices', key: 'invoice_id' }, columns: ['type', 'booking_id', 'amount_cents'] },
  {
    path: 'credit_notes',
    columns: ['credit_note_id', 'invoice_id', 'member_id', 'booking_id', 'reason', 'month', 'issued_at', 'amount_cents', 'credits_cents', 'card_cents'],
  },
]

const OPS: readonly OpDef[] = [
  /* ── slots ── */
  {
    op: 'create_slot',
    page: 'slots',
    form: ['New slot', 'Add a slot', null, 'Create a slot'],
    formV2: ['New session', 'Add a session', null, 'Create a session'],
    submit: ['Create slot', 'Add slot', null, 'Save slot'],
    submitV2: ['Create session', 'Add session', null, 'Save session'],
    success: ['Slot created', 'Slot added'],
    successV2: ['Session created', 'Session added'],
    fields: [
      { arg: 'slot_id', required: true },
      { arg: 'capacity', type: 'integer', required: true },
      { arg: 'starts_at', required: true, hint: 'YYYY-MM-DDTHH:MM:SSZ' },
    ],
    scalars: ['slot_id'],
  },
  {
    op: 'get_slot',
    page: 'slots',
    kind: 'detail',
    scalars: ['slot_id', 'capacity', 'starts_at', 'local_starts_at@9', 'booked', 'available', 'numbered@11', 'overbook_limit@13', 'closed@13'],
    tables: [
      { path: 'waiting', from: 2, scalar: 'text', item: BOOKING },
      { path: 'free_seats', from: 11, scalar: 'integer', item: SEAT },
    ],
  },
  {
    op: 'set_price',
    page: 'slots',
    form: ['Set price', 'Slot rate', null, 'Rate'],
    formV2: ['Set price', 'Session rate', null, 'Rate'],
    submit: ['Save price', 'Apply rate'],
    success: ['Price saved', 'Rate applied'],
    fields: [
      { arg: 'price_cents', type: 'money', required: true },
      { arg: 'currency', from: 15, hint: 'ISO code, for example EUR' },
    ],
    scalars: ['slot_id', 'price_cents', 'currency@15'],
  },
  {
    op: 'number_seats',
    page: 'slots',
    form: ['Seat numbering', 'Assigned seating'],
    submit: ['Number seats', 'Enable assigned seating'],
    success: ['Seats numbered', 'Assigned seating enabled'],
    fields: [],
    scalars: ['slot_id'],
    tables: [{ path: 'assignments', columns: ['booking_id', 'seat_numbers'] }],
  },
  {
    op: 'close_slot',
    page: 'slots',
    form: ['Slot closure', 'Finalize slot'],
    formV2: ['Session closure', 'Finalize session'],
    submit: ['Close slot', 'Finalize'],
    submitV2: ['Close session', 'Finalize'],
    success: ['Slot closed', 'Slot finalized'],
    successV2: ['Session closed', 'Session finalized'],
    confirm: { title: ['Close this slot?', 'Finalize this slot?'], titleV2: ['Close this session?', 'Finalize this session?'] },
    fields: [],
    scalars: ['slot_id', 'compensation_cents'],
    tables: [
      { path: 'expired', scalar: 'text', item: BOOKING },
      { path: 'bumped', scalar: 'text', item: BOOKING },
    ],
  },
  {
    op: 'change_price',
    page: 'slots',
    form: ['Change price', 'Rate revision'],
    submit: ['Schedule price change', 'Revise rate'],
    success: ['Price change saved', 'Rate revised'],
    fields: [
      { arg: 'price_cents', type: 'money', required: true },
      { arg: 'effective_from', required: true, hint: 'YYYY-MM-DDTHH:MM:SSZ' },
    ],
    scalars: ['slot_id', 'price_cents'],
    tables: [{ path: 'adjusted', columns: ['booking_id', 'refunded_cents', 'refund.credits_cents', 'refund.card_cents', 'credit_note_id'] }],
  },
  /* ── bookings ── */
  {
    op: 'reserve',
    page: 'bookings',
    form: ['New booking', 'Book', null, 'Make a booking'],
    formV2: ['New reservation', 'Reserve', null, 'Make a reservation'],
    submit: ['Book', 'Submit booking', null, 'Confirm booking'],
    submitV2: ['Reserve', 'Submit reservation', null, 'Confirm reservation'],
    success: ['Booking saved', 'Request recorded'],
    successV2: ['Reservation saved', 'Request recorded'],
    staged: [2],
    fields: [
      { arg: 'request_id', required: true, stage: 1 },
      { arg: 'member_id', required: true, stage: 0 },
      { arg: 'slot_id', required: true, stage: 0 },
      { arg: 'seats', type: 'integer', from: 6, stage: 1 },
    ],
    scalars: BOOKING_SCALARS,
    tables: BOOKING_TABLES,
    noRefresh: true,
  },
  { op: 'get_booking', page: 'bookings', kind: 'detail', scalars: BOOKING_SCALARS, tables: BOOKING_TABLES },
  {
    op: 'cancel',
    page: 'bookings',
    form: ['Cancellation', 'Cancel the booking'],
    formV2: ['Cancellation', 'Cancel the reservation'],
    submit: ['Cancel booking', 'Cancel now', null, 'Start cancellation'],
    submitV2: ['Cancel reservation', 'Cancel now', null, 'Start cancellation'],
    success: ['Cancellation saved', 'Booking cancelled', null, 'Cancellation done'],
    successV2: ['Cancellation saved', 'Reservation cancelled', null, 'Cancellation done'],
    confirm: {
      title: ['Cancel this booking?', 'Confirm the cancellation?', null, 'Permanent cancellation'],
      titleV2: ['Cancel this reservation?', 'Confirm the cancellation?', null, 'Permanent cancellation'],
    },
    fields: [{ arg: 'seats', key: 'cancel.seats', type: 'integer', from: 8 }],
    scalars: ['booking_id', 'status', 'seats@8', 'refunded_cents@7', 'refund.credits_cents@8', 'refund.card_cents@8', 'refund_rate_bp@9', 'credit_note_id@14'],
    tables: [
      { path: 'promoted', from: 2, scalar: 'text', item: BOOKING },
      { path: 'seat_numbers', from: 11, scalar: 'integer', item: SEAT },
    ],
  },
  {
    op: 'mark_no_show',
    page: ['bookings', null, null, 'slots'],
    form: ['No-show', 'Report a no-show', null, 'Absence at the slot'],
    submit: ['Report no-show', 'Mark absent'],
    success: ['No-show recorded', 'Absence reported'],
    fields: [],
    idAsField: [3],
    scalars: ['booking_id', 'member_id', 'absences_30d', 'suspended_until'],
  },
  {
    op: 'transfer_booking',
    page: 'bookings',
    form: ['Transfer', 'Hand over the booking'],
    formV2: ['Transfer', 'Hand over the reservation'],
    submit: ['Transfer booking', 'Hand over'],
    submitV2: ['Transfer reservation', 'Hand over'],
    success: ['Booking transferred', 'Booking handed over'],
    successV2: ['Reservation transferred', 'Reservation handed over'],
    fields: [{ arg: 'to_member_id', required: true }],
    scalars: ['booking_id', 'member_id', 'fee_cents', 'fee.credits_cents', 'fee.card_cents'],
  },
  {
    op: 'exchange_bookings',
    page: 'bookings',
    form: ['Exchange', 'Swap two bookings'],
    formV2: ['Exchange', 'Swap two reservations'],
    submit: ['Exchange bookings', 'Swap'],
    submitV2: ['Exchange reservations', 'Swap'],
    success: ['Bookings exchanged', 'Swap done'],
    successV2: ['Reservations exchanged', 'Swap done'],
    fields: [{ arg: 'with_booking_id', required: true }],
    scalars: [],
    tables: [{ path: 'exchanged', columns: ['booking_id', 'member_id', 'fee_cents'] }],
  },
  /* ── series ── */
  {
    op: 'create_recurring',
    page: 'series',
    form: ['New series', 'Add a recurrence'],
    submit: ['Create series', 'Add recurrence'],
    success: ['Series created', 'Recurrence added'],
    staged: [2, 3],
    fields: [
      { arg: 'series_id', required: true, stage: 0 },
      { arg: 'weekday', type: 'integer', required: true, stage: 0 },
      { arg: 'start_time', required: true, stage: 0, hint: 'HH:MM' },
      { arg: 'capacity', type: 'integer', required: true, stage: 0 },
      { arg: 'from_date', required: true, stage: 1, hint: 'YYYY-MM-DD' },
      { arg: 'until_date', required: true, stage: 1, hint: 'YYYY-MM-DD' },
    ],
    scalars: ['series_id'],
    tables: [{ path: 'slot_ids', scalar: 'text', item: 'Slot' }],
  },
  { op: 'list_occurrences', page: 'series', kind: 'detail', scalars: ['series_id'], tables: [{ path: 'slot_ids', scalar: 'text', item: 'Slot' }] },
  {
    op: 'add_exception',
    page: 'series',
    form: ['Exception', 'Remove a date'],
    submit: ['Add exception', 'Remove this date'],
    success: ['Exception added', 'Date removed'],
    fields: [{ arg: 'date', required: true, hint: 'YYYY-MM-DD' }],
    scalars: ['series_id', 'date'],
    tables: [{ path: 'cancelled', scalar: 'text', item: BOOKING }],
  },
  /* ── members ── */
  {
    op: 'add_member',
    page: 'members',
    form: ['New member', 'Enroll a customer'],
    submit: ['Add member', 'Enroll'],
    success: ['Member saved', 'Customer enrolled'],
    fields: [
      { arg: 'member_id', required: true },
      { arg: 'role', type: 'choice', options: 'role', required: true },
    ],
    scalars: ['member_id', 'role'],
  },
  {
    op: 'set_tier',
    page: 'members',
    form: ['Member tier', 'Loyalty'],
    submit: ['Save tier', 'Change loyalty status'],
    success: ['Tier saved', 'Loyalty status changed'],
    fields: [{ arg: 'tier', type: 'choice', options: 'tier', required: true }],
    scalars: ['member_id', 'tier'],
    noRefresh: true,
  },
  { op: 'get_wallet', page: ['members', null, 'wallets'], kind: 'detail', scalars: ['member_id', 'balance_cents'], tables: WALLET_TABLES },
  {
    op: 'top_up',
    page: ['members', null, 'wallets'],
    form: ['Top-up', 'Add credits to the wallet'],
    submit: ['Top up', 'Add credits'],
    success: ['Wallet topped up', 'Credits added'],
    fields: [
      { arg: 'amount_cents', key: 'amount_input', type: 'money', required: true },
      { arg: 'currency', from: 15, hint: 'ISO code, for example EUR' },
    ],
    scalars: ['member_id', 'balance_cents', 'credited_cents@15', 'currency@15', 'rate_micro@15', 'expires_at@22'],
  },
  {
    op: 'list_documents',
    page: ['members', null, 'documents'],
    form: ['Documents', 'Accounting documents'],
    submit: ['Show documents', 'View documents'],
    success: ['Member documents', 'Customer documents'],
    fields: [],
    scalars: ['member_id'],
    tables: DOCUMENT_TABLES,
    noRefresh: true,
  },
  {
    op: 'erase_member',
    page: 'members',
    form: ['Erasure', 'Data deletion'],
    submit: ['Erase member', 'Delete customer data'],
    success: ['Member erased', 'Data deleted'],
    confirm: { title: ['Permanently erase this member?', 'Permanently delete this data?'] },
    fields: [],
    scalars: ['member_id', 'bookings_anonymized'],
    tables: [
      { path: 'invoice_ids', scalar: 'text', item: 'Invoice' },
      { path: 'credit_note_ids', scalar: 'text', item: 'Credit note' },
    ],
  },
  /* ── tenants ── */
  {
    op: 'create_tenant',
    page: 'tenants',
    form: ['New tenant', 'Open an organization'],
    submit: ['Create tenant', 'Open organization'],
    success: ['Tenant created', 'Organization opened'],
    fields: [
      { arg: 'tenant_id', required: true },
      { arg: 'owner_id', required: true },
    ],
    scalars: ['tenant_id'],
  },
  {
    op: 'set_timezone',
    page: 'tenants',
    form: ['Site time zone', 'Time zone'],
    submit: ['Save time zone', 'Change time zone'],
    success: ['Time zone saved', 'Time zone changed'],
    fields: [{ arg: 'timezone', type: 'choice', options: 'timezone', required: true }],
    scalars: ['tenant_id', 'timezone'],
  },
  {
    op: 'merge_tenants',
    page: 'tenants',
    form: ['Tenant merge', 'Absorb an organization'],
    submit: ['Merge', 'Absorb'],
    success: ['Tenants merged', 'Organization absorbed'],
    confirm: { title: ['Merge these tenants?', 'Absorb this organization?'] },
    fields: [{ arg: 'source_tenant_id', required: true }],
    scalars: ['tenant_id', 'source_tenant_id'],
    tables: [
      { path: 'renamed', columns: ['kind', 'from', 'to'] },
      { path: 'merged_members', scalar: 'text', item: ['Member', 'Customer'] },
      { path: 'added_members', scalar: 'text', item: ['Member', 'Customer'] },
    ],
  },
  /* ── invoicing, currencies ── */
  {
    op: 'issue_invoices',
    page: 'invoicing',
    form: ['Invoice run', 'Bill a month'],
    submit: ['Issue invoices', 'Bill'],
    success: ['Invoices issued', 'Month billed'],
    fields: [{ arg: 'month', required: true, hint: 'YYYY-MM' }],
    scalars: ['month'],
    tables: [{ path: 'invoice_ids', scalar: 'text', item: 'Invoice' }],
  },
  {
    op: 'set_rate',
    page: 'currencies',
    form: ['Exchange rate', 'Publish a rate'],
    submit: ['Save rate', 'Publish'],
    success: ['Rate saved', 'Rate published'],
    fields: [
      { arg: 'currency', required: true, inPath: true, hint: 'ISO code, for example USD' },
      { arg: 'date', required: true, hint: 'YYYY-MM-DD' },
      { arg: 'rate_micro', key: 'rate_micro_input', type: 'rate', required: true },
    ],
    scalars: ['currency', 'date', 'rate_micro'],
  },
  /* ── reports ── */
  {
    op: 'report_occupancy',
    page: ['reports', null, 'occupancy'],
    form: ['Occupancy report', 'Slot occupancy'],
    submit: ['Show occupancy', 'Compute occupancy'],
    success: ['Occupancy', 'Occupancy computed'],
    fields: [
      { arg: 'from', key: 'report.from', required: true, hint: 'YYYY-MM-DDTHH:MM:SSZ' },
      { arg: 'to', key: 'report.to', required: true, hint: 'YYYY-MM-DDTHH:MM:SSZ' },
      { arg: 'sort' },
      { arg: 'min_fill_bp', type: 'integer' },
      { arg: 'page', type: 'integer' },
      { arg: 'page_size', type: 'integer' },
    ],
    scalars: ['total', 'page', 'page_size', 'pages'],
    tables: [{ path: 'rows', columns: ['slot_id', 'starts_at', 'capacity', 'booked', 'fill_bp'] }],
  },
  {
    op: 'report_revenue',
    page: ['reports', null, 'revenue'],
    form: ['Revenue report', 'Invoiced revenue'],
    submit: ['Show revenue', 'Compute revenue'],
    success: ['Revenue', 'Revenue computed'],
    fields: [
      { arg: 'from_month', required: true, hint: 'YYYY-MM' },
      { arg: 'to_month', required: true, hint: 'YYYY-MM' },
      { arg: 'member_id' },
      { arg: 'sort' },
      { arg: 'page_size', type: 'integer' },
      { arg: 'page', type: 'integer' },
    ],
    scalars: ['total', 'page', 'page_size', 'pages', 'sum_net_cents'],
    tables: [{ path: 'rows', columns: ['invoice_id', 'month', 'member_id', 'total_cents', 'credit_notes_cents', 'net_cents'] }],
  },
]

/* ═══════════════════════════════════════════════════════ resolution */

const split = (s: string): [string, number] => {
  const i = s.indexOf('@')
  return i < 0 ? [s, 1] : [s.slice(0, i), Number(s.slice(i + 1))]
}

function keyLabel(pathV1: string, ctx: string | null, r: number, v2: boolean): string {
  const leafV1 = pathV1.split('.').pop() as string
  const leaf = v2 ? (UI_V2_KEYS[leafV1] ?? leafV1) : leafV1
  const candidates: string[] = []
  if (ctx !== null) candidates.push(`${ctx}.${leafV1}`)
  if (pathV1.includes('.')) candidates.push(v2 ? v2Path(pathV1) : pathV1, pathV1)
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
  if (format === 'money') {
    if (leaf === 'original_amount_cents') out.currencyFrom = 'price_currency'
    else if (leaf === 'price_cents') out.currencyFrom = 'currency'
    out.currency = 'EUR'
  }
  return out
}

/** R1+: the first column stays, money columns come right after it, the rest follows in order. */
function reorder(cols: UiResultField[]): UiResultField[] {
  const [first, ...rest] = cols
  if (first === undefined) return cols
  return [first, ...rest.filter((c) => c.format === 'money'), ...rest.filter((c) => c.format !== 'money')]
}

function resolveResult(def: Pick<OpDef, 'scalars' | 'tables'>, n: number, r: number, v2: boolean): UiResult {
  const fields = def.scalars.map((s) => resultField(s, null, n, r, v2)).filter((x): x is UiResultField => x !== null)
  const tables: UiResultTable[] = []
  for (const t of def.tables ?? []) {
    if ((t.from ?? 1) > n) continue
    const p = v2 ? v2Path(t.path) : t.path
    const name = keyLabel(t.key ?? t.path, null, r, v2)
    if (t.scalar !== undefined) {
      let item = at(t.item ?? 'Item', r)
      if (v2) item = item === 'Booking' ? 'Reservation' : item === 'Slot' ? 'Session' : item
      tables.push({ name, path: p, scalar: true, columns: [{ label: item, path: '', format: t.scalar }] })
      continue
    }
    let cols = (t.columns ?? []).map((c) => resultField(c, t.path, n, r, v2)).filter((x): x is UiResultField => x !== null)
    if (r >= 1) cols = reorder(cols)
    const parent = t.parent !== undefined ? { path: v2 ? v2Path(t.parent.path) : t.parent.path, key: v2 ? v2Path(t.parent.key) : t.parent.key } : undefined
    if (r >= 3 && t.split !== undefined) {
      const keyCol = t.split.columns[0] as string
      const moved = new Set(t.split.columns.slice(1))
      tables.push({ name, path: p, scalar: false, columns: cols.filter((c) => !moved.has(c.path)), ...(parent ? { parent } : {}) })
      tables.push({ name: t.split.name, path: p, scalar: false, columns: cols.filter((c) => c.path === keyCol || moved.has(c.path)), ...(parent ? { parent } : {}) })
      continue
    }
    tables.push({ name, path: p, scalar: false, columns: cols, ...(parent ? { parent } : {}) })
  }
  return { fields, tables }
}

function enumsAt(r: number): Record<string, Record<string, string>> {
  const out: Record<string, Record<string, string>> = {}
  for (const [name, values] of Object.entries(ENUMS)) {
    const t: Record<string, string> = {}
    for (const [v, l] of Object.entries(values)) t[v] = at(l, r)
    out[name] = t
  }
  return out
}

function formatsAt(r: number): UiFormats {
  return {
    instant: r === 0 ? 'long' : r === 3 ? 'iso' : 'short',
    money: r >= 2 ? 'code' : 'symbol',
    percent: r >= 3 ? 'short' : 'fixed',
    boolean: r === 0 ? ['yes', 'no'] : ['Yes', 'No'],
    nullText: r >= 2 ? 'not set' : '—',
    emptyList: r >= 1 ? 'empty' : 'none',
  }
}

const TARGET_BUTTON: Lbl = ['Show', 'Look up', null, 'Open']
const TARGET_FORM: Lbl = ['Search', 'Direct access', null, 'Open a record']
const CONFIRM: Lbl = ['Confirm', 'Yes, continue', null, 'Proceed']
const CANCEL: Lbl = ['Go back', 'No, go back', null, 'Dismiss']
const NEXT: Lbl = 'Next'

function resolveView(n: number, r: number, version: 'v1' | 'v2' | null): UiView {
  const v2 = version === 'v2'
  const transport = transportTable()
  const pages: UiPage[] = []
  for (const p of PAGES.filter((x) => x.from <= n && x.revs.includes(r))) {
    const seg = at(v2 && p.segV2 !== undefined ? p.segV2 : p.seg, r)
    const title = at(v2 && p.titleV2 !== undefined ? p.titleV2 : p.title, r)
    const sec = tabbed(r) && p.section !== undefined ? SECTIONS[p.section] : undefined
    const route = sec !== undefined ? `/app/${sec.seg}/${seg}` : `/app/${seg}`
    const access: UiAccessStep[] = sec !== undefined ? [{ role: 'link', name: at(sec.title, r) }, { role: 'tab', name: title }] : [{ role: 'link', name: title }]
    const out: { id: string; title: string; route: string; access: UiAccessStep[]; target?: NonNullable<UiPage['target']>; detail?: NonNullable<UiPage['detail']> } = { id: p.id, title, route, access }
    if (p.target !== undefined) {
      const arg = v2 ? (UI_V2_KEYS[p.target] ?? p.target) : p.target
      out.target = { arg, label: keyLabel(p.target, null, r, v2), button: at(TARGET_BUTTON, r), form: at(TARGET_FORM, r), route: `${route}/{${arg}}` }
      const d = p.detail
      if (d !== undefined && d.from <= n && (d.revs === undefined || d.revs.includes(r))) {
        const opDef = OPS.find((o) => o.op === d.op) as OpDef
        out.detail = { op: v2 ? (UI_V2_OPERATIONS[d.op] ?? d.op) : d.op, region: at(v2 && d.regionV2 !== undefined ? d.regionV2 : d.region, r), result: resolveResult(opDef, n, r, v2) }
      }
    }
    pages.push(out)
  }
  const operations: UiOperation[] = []
  for (const def of OPS) {
    const c = transport.get(def.op)
    if (c === undefined || c.enters > n) continue
    const pageId = at(def.page, r)
    const page = pages.find((p) => p.id === pageId)
    if (page === undefined) continue
    const opName = v2 ? (UI_V2_OPERATIONS[def.op] ?? def.op) : def.op
    const cv = transport.get(opName) as Transport
    const result = resolveResult(def, n, r, v2)
    const http = { method: cv.method ?? 'POST', path: cv.path ?? '', success: cv.success ?? 200 }
    const idName = cv.identifier === null ? null : v2 ? cv.identifier.v2 : cv.identifier.v1
    // list_documents is the detail view of its page in the revisions where it has its own page.
    if (def.kind === 'detail' || page.detail?.op === opName) {
      if (page.detail === undefined || page.detail.op !== opName) continue
      operations.push({
        op: opName,
        page: pageId,
        kind: 'detail',
        http,
        ...(idName !== null && cv.identifier !== null ? { identifier: { arg: idName, param: cv.identifier.parametre, from: 'target' as const } } : {}),
        result,
        refreshesDetail: false,
      })
      continue
    }
    const fieldDefs: FieldDef[] = [...(def.fields ?? [])].filter((f) => (f.from ?? 1) <= n)
    if ((def.idAsField ?? []).includes(r) && cv.identifier !== null) fieldDefs.unshift({ arg: cv.identifier.v1, required: true, inPath: true })
    const fields: Array<UiField & { stage: number }> = fieldDefs.map((f) => {
      const arg = v2 ? (UI_V2_KEYS[f.arg] ?? f.arg) : f.arg
      const key = f.key === undefined ? undefined : v2 ? f.key.replace(/seats$/u, 'quantity') : f.key
      const o: { label: string; arg: string; type: UiInputType; required: boolean; options?: NonNullable<UiField['options']>; inPath?: boolean; hint?: string; stage: number } = {
        label: key !== undefined ? at(KEYS[key] ?? key, r) : keyLabel(f.arg, null, r, v2),
        arg,
        type: f.type ?? 'text',
        required: f.required === true,
        stage: f.stage ?? 0,
      }
      if (f.options !== undefined) o.options = Object.entries(ENUMS[f.options] ?? {}).map(([value, l]) => ({ value, label: at(l, r) }))
      if (f.inPath === true) o.inPath = true
      if (f.type === 'money') o.hint = 'in units, with a dot and two decimals, for example 12.50'
      else if (f.type === 'rate') o.hint = 'with a dot and six decimals, for example 1.196336'
      else if (f.hint !== undefined) o.hint = f.hint
      return o
    })
    const strip = (f: UiField & { stage: number }): UiField => {
      const { stage: _s, ...rest } = f
      return rest
    }
    const staged = (def.staged ?? []).includes(r)
    const steps: UiFormStep[] = staged
      ? [{ fields: fields.filter((f) => f.stage === 0).map(strip), next: at(NEXT, r) }, { fields: fields.filter((f) => f.stage !== 0).map(strip) }]
      : [{ fields: fields.map(strip) }]
    const lbl = (a: Lbl | undefined, b: Lbl | undefined): string => at((v2 && b !== undefined ? b : a) as Lbl, r)
    let identifier: UiOperation['identifier']
    if (cv.identifier !== null && idName !== null) {
      const pathField = fields.find((f) => f.inPath === true)
      identifier = pathField !== undefined ? { arg: pathField.arg, param: cv.identifier.parametre, from: 'field' } : { arg: idName, param: cv.identifier.parametre, from: 'target' }
    }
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
      refreshesDetail: identifier?.from === 'target' && page.detail !== undefined && page.target?.arg === identifier.arg && def.noRefresh !== true,
    })
  }
  return { version, pages, operations }
}

const mapCache = new Map<string, UiMap>()

/** The resolved UI map of (period, revision). */
export function uiMap(period: number, revision = 0): UiMap {
  if (!Number.isInteger(period) || period < 1 || period > UI_PERIOD_COUNT) throw new Error(`ui map: period ${String(period)} out of 1..${String(UI_PERIOD_COUNT)}`)
  if (!Number.isInteger(revision) || revision < 0 || revision >= UI_REVISION_COUNT) throw new Error(`ui map: revision ${String(revision)} out of 0..${String(UI_REVISION_COUNT - 1)}`)
  const cacheKey = `${String(period)}|${String(revision)}`
  const cached = mapCache.get(cacheKey)
  if (cached !== undefined) return cached
  const n = period
  const r = revision
  const errors: Record<string, string> = {}
  for (const [code, [from, l]] of Object.entries(ERRORS)) if (from <= n) errors[code] = at(l, r)
  const context: { name: string; tenant?: { label: string }; actor?: { label: string }; version?: { label: string; options: string[] } } = {
    name: at(['Session context', 'Session', null, 'Workspace'], r),
  }
  if (n >= 3) context.tenant = { label: at(['Tenant', 'Organization'], r) }
  if (n >= 4) context.actor = { label: at(['Actor', 'User', null, 'Signed in as'], r) }
  if (n >= UI_V2_PERIOD) context.version = { label: at(['Contract version', 'Vocabulary'], r), options: ['v1', 'v2'] }
  const m: UiMap = {
    schema: UI_MAP_SCHEMA,
    period: n,
    revision: r,
    base: '/app/',
    home: { title: at(['Home', 'Dashboard'], r) },
    notFound: { title: at(['Page not found', 'This page does not exist'], r) },
    navigation: { name: at(['Main navigation', 'Menu'], r), tabs: tabbed(r) ? at([' ', ' ', 'Sections', 'Views'], r) : null },
    context,
    outcome: {
      status: at(['Result', 'Confirmation', null, 'Report'], r),
      alert: at(['Error', 'Refusal', null, 'Failure'], r),
      detailAlert: at(['Details unavailable', 'Lookup failed'], r),
    },
    formats: formatsAt(r),
    enums: enumsAt(r),
    errors,
    errorUnknown: at(ERROR_UNKNOWN, r),
    views: n >= UI_V2_PERIOD ? [resolveView(n, r, 'v1'), resolveView(n, r, 'v2')] : [resolveView(n, r, null)],
  }
  mapCache.set(cacheKey, m)
  return m
}

/** The view that serves a step: v2 when the period has versions and the step says 'v2'. */
export function uiViewFor(map: UiMap, version: string | undefined): UiView {
  if (map.views.length === 1) return map.views[0] as UiView
  return (version === 'v2' ? map.views[1] : map.views[0]) as UiView
}

/**
 * The screens a period does NOT have: for each HTTP operation that is not in
 * the period's contract, the page (route) where it appears at its entry period
 * in the same revision, and what would offer it: the submit button of its
 * form, or the region of its detail view.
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
  for (const c of transportTable().values()) {
    if (c.transport !== 'http' || c.enters <= period) continue
    const later = uiMap(c.enters, revision)
    for (const v of later.views) {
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
