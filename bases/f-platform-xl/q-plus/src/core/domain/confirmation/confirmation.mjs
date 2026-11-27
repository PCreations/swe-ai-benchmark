/**
 * Passage d'une réservation à 'confirmed' (à la réservation ou à la
 * promotion) : montant (P7.R3), paiement (P8.R2), places (P11.R3) et
 * instant/rang de confirmation (P1.R3).
 */
import { markBookingConfirmed } from '../booking/booking.mjs'
import { amountDue } from '../pricing/price-calculator.mjs'
import { debitWalletUpTo } from '../wallet/wallet.mjs'
import { assignSeats } from '../seating/seat-allocation.mjs'

/**
 * @typedef {object} ConfirmationClock
 * @property {string} at instant de l'opération
 * @property {() => number} nextRank rang de confirmation suivant, tous locataires confondus
 */

/**
 * @typedef {object} DomainScope portée d'une opération pour le domaine
 * @property {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @property {ConfirmationClock} clock
 * @property {number} [atSeconds] instant de l'opération, en secondes
 */

/**
 * Fixe le montant avec le prix et le niveau de CET instant, puis paie :
 * crédits d'abord (min(solde, montant)), le reste par carte.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @param {import('../booking/booking.mjs').BookingRecord} booking
 */
function chargeBooking(tenant, slot, booking) {
  const member = tenant.members[booking.memberId]
  const amount = amountDue(booking.seats, slot.priceCents, member.tier)
  const credits = debitWalletUpTo(member, amount)
  booking.amountCents = amount
  booking.paidCreditsCents = credits
  booking.paidCardCents = amount - credits
}

/**
 * Confirme la réservation ; `block` est le bloc de places attribué sur un
 * créneau numéroté (null sinon).
 * @param {DomainScope} scope
 * @param {import('../catalog/slot.mjs').SlotRecord} slot
 * @param {import('../booking/booking.mjs').BookingRecord} booking
 * @param {number[] | null} block
 */
export function confirmBooking({ tenant, clock }, slot, booking, block) {
  markBookingConfirmed(booking)
  if (block) assignSeats(booking, block)
  chargeBooking(tenant, slot, booking)
  booking.confirmedAt = clock.at
  booking.confirmationRank = clock.nextRank()
}
