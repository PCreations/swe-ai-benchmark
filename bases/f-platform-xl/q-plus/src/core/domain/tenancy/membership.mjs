/**
 * Annuaire des membres d'un locataire (P4.R1, P4.R4).
 */
import { refuseWhen, ERROR_CODES } from '../../shared/errors.mjs'
import { changeMemberRole, createMemberRecord } from './member.mjs'

/**
 * Membre du locataire, ou undefined.
 * @param {import('./tenant.mjs').TenantRecord} tenant
 * @param {unknown} memberId
 * @returns {import('./member.mjs').MemberRecord | undefined}
 */
export function findMember(tenant, memberId) {
  if (typeof memberId !== 'string') return undefined
  return Object.hasOwn(tenant.members, memberId) ? tenant.members[memberId] : undefined
}

/**
 * Membre du locataire ; NOT_FOUND s'il n'en est pas membre.
 * @param {import('./tenant.mjs').TenantRecord} tenant
 * @param {unknown} memberId
 * @returns {import('./member.mjs').MemberRecord}
 */
export function requireMember(tenant, memberId) {
  const member = findMember(tenant, memberId)
  refuseWhen(member === undefined, ERROR_CODES.NOT_FOUND)
  return /** @type {import('./member.mjs').MemberRecord} */ (member)
}

/**
 * Crée le membre ou remplace son rôle (add_member).
 * @param {import('./tenant.mjs').TenantRecord} tenant
 * @param {string} memberId
 * @param {string} role
 * @returns {import('./member.mjs').MemberRecord}
 */
export function enrollMember(tenant, memberId, role) {
  const existing = findMember(tenant, memberId)
  if (existing) {
    changeMemberRole(existing, role)
    return existing
  }
  const created = createMemberRecord(memberId, role)
  tenant.members[memberId] = created
  return created
}
