/**
 * Exécution d'un remboursement : r_c re-crédité au portefeuille du membre,
 * r_d rendu à la carte (hors système), montants restants diminués (P9.R4).
 */
import { deductRefundFromBooking } from '../booking/booking.mjs'
import { creditWallet } from '../wallet/wallet.mjs'

/**
 * Applique le remboursement à la réservation et au portefeuille.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('../booking/booking.mjs').BookingRecord} booking
 * @param {import('./refund-calculator.mjs').RefundSplit} refund
 */
export function settleRefund(tenant, booking, refund) {
  creditWallet(tenant.members[booking.memberId], refund.creditsCents)
  deductRefundFromBooking(booking, refund)
}
