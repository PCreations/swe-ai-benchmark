/**
 * Bornes numériques du contrat (N-04, P1.R1, P7.R1, P8.R1, P9.R5, P6.R1).
 */

/** Capacité d'un créneau : entier de 1 à 10 000. */
export const CAPACITY_LIMITS = Object.freeze({ min: 1, max: 10000 })

/** Prix par place : entier de 0 à 100 000 000 centimes. */
export const PRICE_LIMITS = Object.freeze({ min: 0, max: 100_000_000 })

/** Rechargement : entier de 1 à 100 000 000 centimes. */
export const TOP_UP_LIMITS = Object.freeze({ min: 1, max: 100_000_000 })

/** Jour ISO 8601 : 1 = lundi ... 7 = dimanche. */
export const WEEKDAY_LIMITS = Object.freeze({ min: 1, max: 7 })

/** Places d'une réservation : entier >= 1. */
export const SEATS_LIMITS = Object.freeze({ min: 1, max: Number.MAX_SAFE_INTEGER })

/** Places d'une réservation sans argument seats. */
export const DEFAULT_SEATS = 1

/** Écart maximal until_date - from_date d'une série, en jours (366 dates). */
export const MAX_SERIES_SPAN_DAYS = 365
