/**
 * Rôles d'un membre dans un locataire (P4.R1).
 */

/** Administrateur : tous les droits, dont add_member, set_price, set_tier. */
export const ROLE_ADMIN = 'admin'

/** Personnel : gestion courante (créneaux, réservations, portefeuilles). */
export const ROLE_STAFF = 'staff'

/** Membre : agit pour lui-même seulement. */
export const ROLE_MEMBER = 'member'

/** Rôles admis par add_member, valeurs exactes. */
export const ROLES = Object.freeze([ROLE_ADMIN, ROLE_STAFF, ROLE_MEMBER])

/**
 * Indique si une valeur est un rôle du contrat.
 * @param {unknown} value
 * @returns {value is string}
 */
export function isRole(value) {
  return ROLES.includes(/** @type {string} */ (value))
}

/**
 * Indique si un rôle est restreint à ses propres ressources (« member:soi »).
 * @param {string} role
 */
export function isSelfScopedRole(role) {
  return role === ROLE_MEMBER
}
