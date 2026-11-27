/**
 * Réponse de mark_no_show (P10.R1, P10.R2) :
 * { ok, booking_id, member_id, absences_30d, suspended_until }.
 */
import { successResponse } from '../../shared/results.mjs'

/**
 * Absence enregistrée.
 * @param {import('../../domain/booking/booking.mjs').BookingRecord} booking
 * @param {number} absenceCount absences_30d
 * @param {string | null} suspendedUntil
 */
export function presentNoShow(booking, absenceCount, suspendedUntil) {
  return successResponse({
    booking_id: booking.bookingId,
    member_id: booking.memberId,
    absences_30d: absenceCount,
    suspended_until: suspendedUntil,
  })
}
