/**
 * create_recurring {series_id, weekday, start_time, capacity, from_date,
 * until_date} (P9.R5, T70-07) — admin, staff.
 *
 * Après la validation : series_id déjà pris, ou slot_id d'une seule
 * occurrence déjà pris -> ALREADY_EXISTS, rien n'est créé (tout ou rien).
 * Une occurrence par date locale ; starts_at = instant UTC de
 * '<date> <start_time>' en heure murale du fuseau courant du site.
 */
import { ERROR_CODES, refuseWhen } from '../../shared/errors.mjs'
import { planOccurrences } from '../../domain/catalog/occurrence-planner.mjs'
import { createSeriesRecord, occurrenceSlotId } from '../../domain/catalog/series.mjs'
import { addSeries, findSeries } from '../../domain/catalog/series-directory.mjs'
import { addSlot, isSlotIdTaken } from '../../domain/catalog/slot-directory.mjs'
import { presentSeriesOccurrences } from '../presenters/catalog-presenter.mjs'
import { readRecurringRequest } from './recurring-request.mjs'

/**
 * Indique si la série ou l'une de ses occurrences existe déjà.
 * @param {import('../../domain/tenancy/tenant.mjs').TenantRecord} tenant
 * @param {string} seriesId
 * @param {{ date: string }[]} planned
 */
function collidesWithExisting(tenant, seriesId, planned) {
  if (findSeries(tenant, seriesId)) return true
  return planned.some(({ date }) => isSlotIdTaken(tenant, occurrenceSlotId(seriesId, date)))
}

/**
 * Crée la série et ses créneaux.
 * @param {import('../../domain/tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('./recurring-request.mjs').RecurringRequest} request
 * @param {{ date: string, startsAt: string }[]} planned
 */
function createSeriesSlots(tenant, request, planned) {
  const series = createSeriesRecord(request.seriesId, planned.map(({ date }) => date))
  addSeries(tenant, series)
  for (const { date, startsAt } of planned) {
    const slotId = occurrenceSlotId(request.seriesId, date)
    addSlot(tenant, { slotId, capacity: request.capacity, startsAt, seriesId: request.seriesId })
  }
  return series
}

/**
 * Exécute create_recurring.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runCreateRecurring({ tenant, args }) {
  const request = readRecurringRequest(args)
  const planned = planOccurrences({ ...request, timezone: tenant.timezone })
  refuseWhen(collidesWithExisting(tenant, request.seriesId, planned), ERROR_CODES.ALREADY_EXISTS)
  const series = createSeriesSlots(tenant, request, planned)
  return presentSeriesOccurrences(series.seriesId, series.occurrences)
}
