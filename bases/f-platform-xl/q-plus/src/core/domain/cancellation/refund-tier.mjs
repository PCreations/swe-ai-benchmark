/**
 * Paliers d'annulation en heure MURALE du site (P9.R3).
 *
 * Ls = heure murale du début ; D48 = instant de (Ls - 2 jours de
 * calendrier, même heure) ; D24 = instant de (Ls - 1 jour), convertis par
 * P9.R2. at < D48 -> 10000 ; D48 <= at < D24 -> 5000 ; at >= D24 -> 0.
 */
import { instantToWallSeconds, shiftWallByDays, wallSecondsToInstant } from '../../time/zone-conversion.mjs'

/** Taux d'une annulation avant D48, et de toute annulation d'office. */
export const FULL_REFUND_RATE_BP = 10000

/** Taux d'une annulation entre D48 (inclus) et D24 (exclu). */
export const HALF_REFUND_RATE_BP = 5000

/** Taux d'une annulation à partir de D24, y compris après le début. */
export const NO_REFUND_RATE_BP = 0

/**
 * Bornes D48 et D24, en secondes UTC.
 * @param {string} zone fuseau du site
 * @param {number} startSeconds début du créneau
 * @returns {{ d48: number, d24: number }}
 */
export function cancellationDeadlines(zone, startSeconds) {
  const startWall = instantToWallSeconds(zone, startSeconds)
  return {
    d48: wallSecondsToInstant(zone, shiftWallByDays(startWall, -2)),
    d24: wallSecondsToInstant(zone, shiftWallByDays(startWall, -1)),
  }
}

/**
 * Taux du palier pour une annulation à `atSeconds`.
 * @param {string} zone
 * @param {number} startSeconds
 * @param {number} atSeconds
 */
export function refundRateAt(zone, startSeconds, atSeconds) {
  const { d48, d24 } = cancellationDeadlines(zone, startSeconds)
  if (atSeconds < d48) return FULL_REFUND_RATE_BP
  if (atSeconds < d24) return HALF_REFUND_RATE_BP
  return NO_REFUND_RATE_BP
}
