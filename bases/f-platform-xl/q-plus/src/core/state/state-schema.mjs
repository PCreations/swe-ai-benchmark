/**
 * Forme attendue d'un instantané relu : chaque enregistrement porte ses
 * champs avec le bon type. Les champs sont ceux des fabriques du domaine
 * (createTenantRecord, createMemberRecord, createSlotRecord,
 * createSeriesRecord, createBookingRecord).
 */
import { isInteger, isPlainObject } from '../shared/guards.mjs'
import { rejectStateWhen } from './state-errors.mjs'

/** Prédicats de type par nom. */
const TYPE_CHECKS = Object.freeze({
  string: (value) => typeof value === 'string',
  integer: isInteger,
  boolean: (value) => typeof value === 'boolean',
  object: isPlainObject,
  array: Array.isArray,
  nullableString: (value) => value === null || typeof value === 'string',
  nullableInteger: (value) => value === null || isInteger(value),
})

/** Champs d'un locataire. */
export const TENANT_FIELDS = Object.freeze({
  tenantId: 'string', ownerId: 'nullableString', timezone: 'string', members: 'object',
  slots: 'object', series: 'object', bookings: 'object', bookingCount: 'integer', replies: 'object',
})

/** Champs d'un membre. */
export const MEMBER_FIELDS = Object.freeze({
  memberId: 'string', role: 'string', tier: 'string', balanceCents: 'integer',
  absenceInstants: 'array', suspendedUntil: 'nullableString',
})

/** Champs d'un créneau. */
export const SLOT_FIELDS = Object.freeze({
  slotId: 'string', capacity: 'integer', startsAt: 'string', priceCents: 'integer',
  numbered: 'boolean', waiting: 'array', bookingIds: 'array', seriesId: 'nullableString',
})

/** Champs d'une série. */
export const SERIES_FIELDS = Object.freeze({ seriesId: 'string', occurrences: 'array', exceptedDates: 'array' })

/** Champs d'une réservation. */
export const BOOKING_FIELDS = Object.freeze({
  bookingId: 'string', memberId: 'string', slotId: 'string', seats: 'integer', status: 'string',
  creationIndex: 'integer', amountCents: 'integer', paidCreditsCents: 'integer', paidCardCents: 'integer',
  retainedFeesCents: 'integer', noShow: 'boolean', seatNumbers: 'array',
  confirmedAt: 'nullableString', confirmationRank: 'nullableInteger',
})

/**
 * Vérifie qu'un enregistrement porte chaque champ avec son type.
 * @param {unknown} record
 * @param {Readonly<Record<string, string>>} fields
 * @param {string} where chemin pour le message d'erreur
 */
export function assertRecordShape(record, fields, where) {
  rejectStateWhen(!isPlainObject(record), `${where} is not an object`)
  for (const [name, type] of Object.entries(fields)) {
    const value = /** @type {Record<string, unknown>} */ (record)[name]
    rejectStateWhen(!TYPE_CHECKS[type](value), `${where}.${name} is not ${type}`)
  }
}

/**
 * Vérifie chaque enregistrement d'une table.
 * @param {Record<string, unknown>} table
 * @param {Readonly<Record<string, string>>} fields
 * @param {string} where
 */
function assertTableShape(table, fields, where) {
  for (const [key, record] of Object.entries(table)) assertRecordShape(record, fields, `${where}[${key}]`)
}

/**
 * Vérifie la forme d'un locataire et de ses tables.
 * @param {unknown} tenant
 * @param {string} where
 */
export function assertTenantShape(tenant, where) {
  assertRecordShape(tenant, TENANT_FIELDS, where)
  const record = /** @type {import('../domain/tenancy/tenant.mjs').TenantRecord} */ (tenant)
  assertTableShape(record.members, MEMBER_FIELDS, `${where}.members`)
  assertTableShape(record.slots, SLOT_FIELDS, `${where}.slots`)
  assertTableShape(record.series, SERIES_FIELDS, `${where}.series`)
  assertTableShape(record.bookings, BOOKING_FIELDS, `${where}.bookings`)
}

/**
 * Vérifie la forme de l'état complet.
 * @param {unknown} state
 * @param {string} schema identifiant de format attendu
 */
export function assertCoreStateShape(state, schema) {
  rejectStateWhen(!isPlainObject(state), 'state is not an object')
  const record = /** @type {Record<string, any>} */ (state)
  rejectStateWhen(record.schema !== schema, `unknown schema ${String(record.schema)}`)
  rejectStateWhen(!isInteger(record.confirmationCount), 'confirmationCount is not integer')
  rejectStateWhen(!isPlainObject(record.tenants), 'tenants is not an object')
  for (const [tenantId, tenant] of Object.entries(record.tenants)) assertTenantShape(tenant, `tenants[${tenantId}]`)
}
