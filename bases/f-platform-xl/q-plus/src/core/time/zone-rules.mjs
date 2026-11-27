/**
 * Règles des fuseaux du site (P9.R1, P9.R2).
 *
 * 'UTC' : +00:00 toute l'année.
 * 'Europe/Paris' : +01:00, sauf de 01:00:00Z le dernier dimanche de mars
 * (inclus) à 01:00:00Z le dernier dimanche d'octobre (exclu) : +02:00.
 */
import { SECONDS_PER_DAY, SECONDS_PER_HOUR, civilFromDayNumber, lastSundayOfMonth } from './civil-calendar.mjs'
import { splitSeconds } from './utc-instant.mjs'

/** Fuseau par défaut de tout locataire. */
export const DEFAULT_TIMEZONE = 'UTC'

/** Fuseau d'Europe centrale admis par le contrat. */
export const PARIS_TIMEZONE = 'Europe/Paris'

/** Fuseaux admis par set_timezone, valeurs exactes. */
export const SUPPORTED_TIMEZONES = Object.freeze([DEFAULT_TIMEZONE, PARIS_TIMEZONE])

/** Décalages possibles de chaque fuseau, du plus petit au plus grand. */
const ZONE_OFFSETS = Object.freeze({
  [DEFAULT_TIMEZONE]: Object.freeze([0]),
  [PARIS_TIMEZONE]: Object.freeze([SECONDS_PER_HOUR, 2 * SECONDS_PER_HOUR]),
})

/**
 * Indique si une valeur est un fuseau admis (comparaison exacte).
 * @param {unknown} value
 * @returns {value is string}
 */
export function isSupportedTimezone(value) {
  return SUPPORTED_TIMEZONES.includes(/** @type {string} */ (value))
}

/**
 * Décalages possibles d'un fuseau admis, croissants.
 * @param {string} zone
 * @returns {readonly number[]}
 */
export function possibleOffsets(zone) {
  return ZONE_OFFSETS[zone]
}

/**
 * Bornes UTC de l'heure d'été de Paris pour une année : [start, end[.
 * @param {number} year
 * @returns {{ start: number, end: number }}
 */
export function parisSummerBounds(year) {
  const transitionSecond = SECONDS_PER_HOUR
  return {
    start: lastSundayOfMonth(year, 3) * SECONDS_PER_DAY + transitionSecond,
    end: lastSundayOfMonth(year, 10) * SECONDS_PER_DAY + transitionSecond,
  }
}

/**
 * Décalage de Paris à un instant.
 * @param {number} instant secondes UTC
 */
function parisOffsetAt(instant) {
  const { year } = civilFromDayNumber(splitSeconds(instant).dayNumber)
  const { start, end } = parisSummerBounds(year)
  const isSummer = instant >= start && instant < end
  return isSummer ? 2 * SECONDS_PER_HOUR : SECONDS_PER_HOUR
}

/**
 * Décalage UTC, en secondes, du fuseau `zone` à l'instant donné.
 * @param {string} zone
 * @param {number} instant secondes UTC
 */
export function utcOffsetAt(zone, instant) {
  if (zone === PARIS_TIMEZONE) return parisOffsetAt(instant)
  return 0
}
