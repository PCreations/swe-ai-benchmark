/**
 * Écriture d'un décalage UTC au format '+HH:MM' / '-HH:MM'.
 */
import { SECONDS_PER_HOUR, SECONDS_PER_MINUTE } from './civil-calendar.mjs'
import { padDigits } from './digits.mjs'

/**
 * '+HH:MM' d'un décalage en secondes.
 * @param {number} offsetSeconds
 */
export function formatUtcOffset(offsetSeconds) {
  const sign = offsetSeconds < 0 ? '-' : '+'
  const magnitude = Math.abs(offsetSeconds)
  const hours = Math.floor(magnitude / SECONDS_PER_HOUR)
  const minutes = Math.floor((magnitude % SECONDS_PER_HOUR) / SECONDS_PER_MINUTE)
  return `${sign}${padDigits(hours, 2)}:${padDigits(minutes, 2)}`
}
