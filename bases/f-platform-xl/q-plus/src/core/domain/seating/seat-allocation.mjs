/**
 * Attribution et libération des places numérotées (P11.R3, P11.R5).
 */
import { sortedSeats } from './seat-map.mjs'

/**
 * Attribue un bloc de places à une réservation.
 * @param {import('../booking/booking.mjs').BookingRecord} booking
 * @param {number[]} block places consécutives
 */
export function assignSeats(booking, block) {
  booking.seatNumbers = sortedSeats(block)
}

/**
 * Libère les k places de PLUS GRANDS numéros (annulation partielle) ;
 * la réservation garde les autres.
 * @param {import('../booking/booking.mjs').BookingRecord} booking
 * @param {number} count k
 * @returns {number[]} places gardées, croissantes
 */
export function releaseHighestSeats(booking, count) {
  const kept = sortedSeats(booking.seatNumbers).slice(0, booking.seatNumbers.length - count)
  booking.seatNumbers = kept
  return [...kept]
}

/**
 * Libère toutes les places de la réservation (annulation totale).
 * @param {import('../booking/booking.mjs').BookingRecord} booking
 */
export function releaseAllSeats(booking) {
  booking.seatNumbers = []
}
