/**
 * add_exception {series_id, date} (P5.R2, T70-09, Q04) — admin, staff.
 *
 * Si date n'est pas une occurrence COURANTE de la série (série inconnue,
 * jour différent, hors bornes, déjà exceptée) -> NOT_FOUND. Sinon le
 * créneau n'existe plus et ses réservations actives passent cancelled
 * (remboursement intégral des confirmed). Réponse : cancelled, booking_id
 * annulés dans l'ordre de création.
 */
import { ERROR_CODES, refuseWhen } from '../../shared/errors.mjs'
import { exceptOccurrence, findCurrentOccurrence } from '../../domain/catalog/series.mjs'
import { requireSeries } from '../../domain/catalog/series-directory.mjs'
import { findSlot, withdrawSlot } from '../../domain/catalog/slot-directory.mjs'
import { cancelAllOnWithdrawal } from '../../domain/cancellation/forced-cancellation.mjs'
import { presentException } from '../presenters/catalog-presenter.mjs'

/**
 * Retire l'occurrence et annule d'office ses réservations.
 * @param {import('../../domain/tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../../domain/catalog/series.mjs').SeriesRecord} series
 * @param {import('../../domain/catalog/series.mjs').OccurrenceRecord} occurrence
 * @returns {string[]}
 */
function withdrawOccurrence(tenant, series, occurrence) {
  const slot = findSlot(tenant, occurrence.slotId)
  const cancelled = slot ? cancelAllOnWithdrawal(tenant, slot) : []
  exceptOccurrence(series, occurrence.date)
  withdrawSlot(tenant, occurrence.slotId)
  return cancelled
}

/**
 * Exécute add_exception.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runAddException({ tenant, args }) {
  const series = requireSeries(tenant, args.series_id)
  const occurrence = findCurrentOccurrence(series, args.date)
  refuseWhen(occurrence === undefined, ERROR_CODES.NOT_FOUND)
  const current = /** @type {import('../../domain/catalog/series.mjs').OccurrenceRecord} */ (occurrence)
  const cancelled = withdrawOccurrence(tenant, series, current)
  return presentException(series.seriesId, current.date, cancelled)
}
