/**
 * Suspension d'un membre (P10.R2, P10.R3).
 *
 * absences_30d >= 3 : suspended_until = max(ancienne valeur, at + 7 j), où
 * at est l'instant de mark_no_show. reserve est refusée SUSPENDED tant que
 * at < suspended_until.
 */
import { instantToSeconds, secondsToInstant } from '../../time/utc-instant.mjs'
import { SUSPENSION_THRESHOLD } from './absence-window.mjs'

/** Durée d'une suspension : 7 x 86400 s. */
export const SUSPENSION_SECONDS = 7 * 86400

/**
 * Fin de suspension en secondes, ou -Infinity si jamais suspendu.
 * @param {import('../tenancy/member.mjs').MemberRecord} member
 */
function suspensionEndSeconds(member) {
  return member.suspendedUntil === null ? -Infinity : instantToSeconds(member.suspendedUntil)
}

/**
 * Indique si le membre est suspendu à l'instant `atSeconds`.
 * @param {import('../tenancy/member.mjs').MemberRecord} member
 * @param {number} atSeconds
 */
export function isSuspendedAt(member, atSeconds) {
  return atSeconds < suspensionEndSeconds(member)
}

/**
 * Applique la suspension si le seuil est atteint ; rend suspended_until.
 * @param {import('../tenancy/member.mjs').MemberRecord} member
 * @param {number} absenceCount absences_30d
 * @param {number} atSeconds instant de mark_no_show
 * @returns {string | null}
 */
export function applySuspension(member, absenceCount, atSeconds) {
  if (absenceCount >= SUSPENSION_THRESHOLD) {
    const end = Math.max(suspensionEndSeconds(member), atSeconds + SUSPENSION_SECONDS)
    member.suspendedUntil = secondsToInstant(end)
  }
  return member.suspendedUntil
}
