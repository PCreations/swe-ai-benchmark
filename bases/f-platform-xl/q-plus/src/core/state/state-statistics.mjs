/**
 * Statistiques de l'état du cœur, pour le diagnostic (journal de
 * démarrage, inspection par un opérateur). Lecture seule.
 */
import { isActiveBooking } from '../domain/booking/booking-status.mjs'

/**
 * @typedef {object} CoreStatistics
 * @property {number} tenants
 * @property {number} members
 * @property {number} slots
 * @property {number} series
 * @property {number} bookings
 * @property {number} activeBookings
 * @property {number} confirmations
 */

/**
 * Nombre d'entrées d'une table.
 * @param {Record<string, unknown>} table
 */
function countEntries(table) {
  return Object.keys(table).length
}

/**
 * Statistiques d'un locataire.
 * @param {import('../domain/tenancy/tenant.mjs').TenantRecord} tenant
 */
function tenantStatistics(tenant) {
  const bookings = Object.values(tenant.bookings)
  return {
    members: countEntries(tenant.members),
    slots: countEntries(tenant.slots),
    series: countEntries(tenant.series),
    bookings: bookings.length,
    activeBookings: bookings.filter(isActiveBooking).length,
  }
}

/**
 * Statistiques de l'état complet.
 * @param {import('./core-state.mjs').CoreState} state
 * @returns {CoreStatistics}
 */
export function describeCoreState(state) {
  const totals = { tenants: 0, members: 0, slots: 0, series: 0, bookings: 0, activeBookings: 0 }
  for (const tenant of Object.values(state.tenants)) {
    const stats = tenantStatistics(tenant)
    totals.tenants += 1
    for (const key of Object.keys(stats)) totals[key] += stats[key]
  }
  return { ...totals, confirmations: state.confirmationCount }
}
