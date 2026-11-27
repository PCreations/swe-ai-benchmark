/**
 * Admission tout ou rien d'une nouvelle réservation (P11.R3).
 *
 * Une demande qui tient est confirmed pour toutes ses places, même si des
 * réservations plus anciennes attendent ; sinon elle entre ENTIÈRE en
 * queue de file (waiting).
 */
import { confirmBooking } from '../confirmation/confirmation.mjs'
import { enqueueBooking } from '../queue/waitlist.mjs'
import { evaluateFit } from './fit.mjs'

/**
 * Admet la réservation : confirmation ou mise en file.
 * @param {import('../confirmation/confirmation.mjs').DomainScope} scope
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @param {import('../booking/booking.mjs').BookingRecord} booking
 * @returns {boolean} true si confirmée
 */
export function admitBooking(scope, slot, booking) {
  const fit = evaluateFit(scope.tenant, slot, booking.seats)
  if (fit.fits) {
    confirmBooking(scope, slot, booking, fit.block)
    return true
  }
  enqueueBooking(slot, booking.bookingId)
  return false
}
