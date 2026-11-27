/**
 * Permissions par opération (P4.R3 et clauses des opérations suivantes).
 *
 * `roles` : rôles admis ; `selfScoped` : un `member` n'agit que sur
 * lui-même ou ses propres réservations (le contrôle de propriété est fait
 * par l'opération, à l'endroit que fixe sa clause).
 */
import { ROLE_ADMIN, ROLE_MEMBER, ROLE_STAFF } from './roles.mjs'
import {
  OP_ADD_EXCEPTION,
  OP_ADD_MEMBER,
  OP_CANCEL,
  OP_CREATE_RECURRING,
  OP_CREATE_SLOT,
  OP_GET_BOOKING,
  OP_GET_SLOT,
  OP_GET_WALLET,
  OP_LIST_OCCURRENCES,
  OP_MARK_NO_SHOW,
  OP_NUMBER_SEATS,
  OP_RESERVE,
  OP_SET_PRICE,
  OP_SET_TIER,
  OP_SET_TIMEZONE,
  OP_TOP_UP,
} from '../../contract/operation-names.mjs'

const ADMIN_ONLY = Object.freeze([ROLE_ADMIN])
const ADMIN_STAFF = Object.freeze([ROLE_ADMIN, ROLE_STAFF])
const EVERY_ROLE = Object.freeze([ROLE_ADMIN, ROLE_STAFF, ROLE_MEMBER])

/** Rôles admis par opération. create_tenant n'a pas de contrôle d'acteur. */
export const OPERATION_ROLES = Object.freeze({
  [OP_ADD_MEMBER]: ADMIN_ONLY,
  [OP_CREATE_SLOT]: ADMIN_STAFF,
  [OP_RESERVE]: EVERY_ROLE,
  [OP_CANCEL]: EVERY_ROLE,
  [OP_GET_BOOKING]: EVERY_ROLE,
  [OP_GET_SLOT]: EVERY_ROLE,
  [OP_ADD_EXCEPTION]: ADMIN_STAFF,
  [OP_LIST_OCCURRENCES]: EVERY_ROLE,
  [OP_CREATE_RECURRING]: ADMIN_STAFF,
  [OP_SET_PRICE]: ADMIN_ONLY,
  [OP_SET_TIER]: ADMIN_ONLY,
  [OP_TOP_UP]: ADMIN_STAFF,
  [OP_GET_WALLET]: EVERY_ROLE,
  [OP_SET_TIMEZONE]: ADMIN_ONLY,
  [OP_MARK_NO_SHOW]: ADMIN_STAFF,
  [OP_NUMBER_SEATS]: ADMIN_ONLY,
})

/**
 * Indique si un rôle peut lancer l'opération.
 * @param {string} operation
 * @param {string} role
 */
export function isRoleAllowed(operation, role) {
  const allowed = OPERATION_ROLES[operation]
  return Array.isArray(allowed) && allowed.includes(role)
}
