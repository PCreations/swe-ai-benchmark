/**
 * Fenêtre glissante des absences (P10.R2).
 *
 * L'instant d'une absence est le starts_at de son créneau. À
 * l'enregistrement d'une absence d'instant T, absences_30d compte les
 * absences du membre (celle-ci comprise) d'instant dans ]T - 30 j, T].
 */

/** Durée de la fenêtre : 30 x 86400 s. */
export const ABSENCE_WINDOW_SECONDS = 30 * 86400

/** Seuil de suspension. */
export const SUSPENSION_THRESHOLD = 3

/**
 * Indique si un instant est dans ]T - 30 j, T].
 * @param {number} instant
 * @param {number} reference T
 */
export function isWithinAbsenceWindow(instant, reference) {
  return instant > reference - ABSENCE_WINDOW_SECONDS && instant <= reference
}

/**
 * Nombre d'absences d'instant dans ]T - 30 j, T].
 * @param {number[]} absenceInstants
 * @param {number} reference T
 */
export function countAbsencesInWindow(absenceInstants, reference) {
  return absenceInstants.filter((instant) => isWithinAbsenceWindow(instant, reference)).length
}

/**
 * Enregistre une absence d'instant T et rend absences_30d.
 * @param {import('../tenancy/member.mjs').MemberRecord} member
 * @param {number} reference T
 */
export function recordAbsence(member, reference) {
  member.absenceInstants.push(reference)
  return countAbsencesInWindow(member.absenceInstants, reference)
}
