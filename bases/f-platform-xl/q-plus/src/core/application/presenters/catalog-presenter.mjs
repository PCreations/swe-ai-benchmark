/**
 * Réponses des opérations de créneaux et de séries (P1.R1, P1.R7, P2.R3,
 * P5.R2, P5.R3, P7.R1, P9.R2, P9.R5, P11.R5).
 */
import { successResponse } from '../../shared/results.mjs'
import { bookedSeatCount } from '../../domain/catalog/slot-occupancy.mjs'
import { localStartOfSlot } from '../../domain/catalog/slot-schedule.mjs'
import { queuedBookingIds } from '../../domain/queue/waitlist.mjs'
import { freeSeatNumbers } from '../../domain/seating/seat-map.mjs'

/**
 * create_slot : { ok, slot_id }.
 * @param {import('../../domain/catalog/slot.mjs').SlotRecord} slot
 */
export function presentSlotCreated(slot) {
  return successResponse({ slot_id: slot.slotId })
}

/**
 * set_price : { ok, slot_id, price_cents }.
 * @param {import('../../domain/catalog/slot.mjs').SlotRecord} slot
 */
export function presentSlotPrice(slot) {
  return successResponse({ slot_id: slot.slotId, price_cents: slot.priceCents })
}

/**
 * Champs de places numérotées : numbered, et free_seats si numéroté.
 * @param {import('../../domain/tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../../domain/catalog/slot.mjs').SlotRecord} slot
 */
function seatingFields(tenant, slot) {
  if (!slot.numbered) return { numbered: false }
  return { numbered: true, free_seats: freeSeatNumbers(tenant, slot) }
}

/**
 * get_slot : capacity, starts_at, booked, available, waiting,
 * local_starts_at (fuseau courant du site), numbered, free_seats.
 * @param {import('../../domain/tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../../domain/catalog/slot.mjs').SlotRecord} slot
 */
export function presentSlot(tenant, slot) {
  const booked = bookedSeatCount(tenant, slot)
  return successResponse({
    slot_id: slot.slotId,
    capacity: slot.capacity,
    starts_at: slot.startsAt,
    booked,
    available: slot.capacity - booked,
    waiting: queuedBookingIds(slot),
    local_starts_at: localStartOfSlot(tenant, slot),
    ...seatingFields(tenant, slot),
  })
}

/**
 * create_recurring et list_occurrences : { ok, series_id, slot_ids }.
 * @param {string} seriesId
 * @param {{ slotId: string }[]} occurrences ordre chronologique
 */
export function presentSeriesOccurrences(seriesId, occurrences) {
  return successResponse({ series_id: seriesId, slot_ids: occurrences.map((occurrence) => occurrence.slotId) })
}

/**
 * add_exception : { ok, series_id, date, cancelled }.
 * @param {string} seriesId
 * @param {string} date
 * @param {string[]} cancelled booking_id, ordre de création
 */
export function presentException(seriesId, date, cancelled) {
  return successResponse({ series_id: seriesId, date, cancelled })
}
