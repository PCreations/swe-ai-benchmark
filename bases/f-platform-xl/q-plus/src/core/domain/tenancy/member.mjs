/**
 * Membre d'un locataire : rôle (P4.R1), niveau de remise (P7.R2),
 * portefeuille (P8.R1), absences et suspension (P10).
 */

/** Niveau de remise d'un nouveau membre. */
export const DEFAULT_TIER = 'none'

/**
 * @typedef {object} MemberRecord
 * @property {string} memberId
 * @property {string} role
 * @property {string} tier
 * @property {number} balanceCents solde du portefeuille, entier >= 0
 * @property {number[]} absenceInstants instants (secondes) des absences enregistrées
 * @property {string | null} suspendedUntil instant UTC, null si jamais suspendu
 */

/**
 * Nouveau membre.
 * @param {string} memberId
 * @param {string} role
 * @returns {MemberRecord}
 */
export function createMemberRecord(memberId, role) {
  return {
    memberId,
    role,
    tier: DEFAULT_TIER,
    balanceCents: 0,
    absenceInstants: [],
    suspendedUntil: null,
  }
}

/**
 * Remplace le rôle d'un membre existant.
 * @param {MemberRecord} member
 * @param {string} role
 */
export function changeMemberRole(member, role) {
  member.role = role
}

/**
 * Change le niveau de remise d'un membre.
 * @param {MemberRecord} member
 * @param {string} tier
 */
export function changeMemberTier(member, tier) {
  member.tier = tier
}
