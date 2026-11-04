/**
 * Conversions entre instants UTC et heure murale du site (P9.R2).
 *
 * Une heure murale est représentée en « secondes murales » : le nombre de
 * secondes qu'aurait l'instant si l'heure locale était de l'UTC.
 *
 * Heure murale -> instant : une heure INEXISTANTE (saut de printemps) est
 * lue avec le décalage d'avant le saut ; une heure AMBIGUË (automne)
 * désigne sa première occurrence.
 */
import { SECONDS_PER_DAY } from './civil-calendar.mjs'
import { formatUtcOffset } from './offset-format.mjs'
import { formatDateTimeBody } from './utc-instant.mjs'
import { possibleOffsets, utcOffsetAt } from './zone-rules.mjs'

/**
 * Secondes murales du site à un instant.
 * @param {string} zone
 * @param {number} instant secondes UTC
 */
export function instantToWallSeconds(zone, instant) {
  return instant + utcOffsetAt(zone, instant)
}

/**
 * Décalages qui lisent l'heure murale de façon cohérente (l'instant obtenu
 * a bien ce décalage).
 * @param {string} zone
 * @param {number} wall secondes murales
 */
function consistentOffsets(zone, wall) {
  return possibleOffsets(zone).filter((offset) => utcOffsetAt(zone, wall - offset) === offset)
}

/**
 * Décalage retenu pour une heure murale.
 * Ambiguë : le plus grand décalage (première occurrence).
 * Inexistante : le décalage en vigueur juste avant le saut.
 * @param {string} zone
 * @param {number} wall
 */
function chooseWallOffset(zone, wall) {
  const offsets = consistentOffsets(zone, wall)
  if (offsets.length > 0) return Math.max(...offsets)
  const largest = Math.max(...possibleOffsets(zone))
  return utcOffsetAt(zone, wall - largest)
}

/**
 * Instant UTC d'une heure murale du site.
 * @param {string} zone
 * @param {number} wall secondes murales
 * @returns {number} secondes UTC
 */
export function wallSecondsToInstant(zone, wall) {
  return wall - chooseWallOffset(zone, wall)
}

/**
 * Heure murale décalée d'un nombre de jours de calendrier (même heure).
 * @param {number} wall
 * @param {number} days négatif pour reculer
 */
export function shiftWallByDays(wall, days) {
  return wall + days * SECONDS_PER_DAY
}

/**
 * 'AAAA-MM-JJTHH:MM:SS+HH:MM' : heure locale d'un instant, avec le
 * décalage en vigueur à cet instant.
 * @param {string} zone
 * @param {number} instant secondes UTC
 */
export function formatLocalInstant(zone, instant) {
  const offset = utcOffsetAt(zone, instant)
  return `${formatDateTimeBody(instant + offset)}${formatUtcOffset(offset)}`
}
