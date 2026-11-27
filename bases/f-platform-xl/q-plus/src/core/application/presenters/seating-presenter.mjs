/**
 * Réponse de number_seats (P11.R1, P11.R2) :
 * { ok, slot_id, assignments: [{ booking_id, seat_numbers }] }.
 */
import { successResponse } from '../../shared/results.mjs'

/**
 * Affectation dans l'ordre d'affectation.
 * @param {import('../../domain/catalog/slot.mjs').SlotRecord} slot
 * @param {{ bookingId: string, seatNumbers: number[] }[]} assignment
 */
export function presentSeatAssignment(slot, assignment) {
  return successResponse({
    slot_id: slot.slotId,
    assignments: assignment.map(({ bookingId, seatNumbers }) => ({
      booking_id: bookingId,
      seat_numbers: [...seatNumbers],
    })),
  })
}
