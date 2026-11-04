/**
 * Contrôles d'enveloppe (P3.R2, P4.R2) puis de propriété (P4.R3).
 *
 * Ordre : (1) tenant inconnu -> NOT_FOUND ; (2) actor absent ou non membre
 * -> FORBIDDEN ; (3) rôle non autorisé -> FORBIDDEN.
 */
import { ERROR_CODES, refuseWhen } from '../shared/errors.mjs'
import { findMember } from '../domain/tenancy/membership.mjs'
import { isRoleAllowed } from '../domain/tenancy/permissions.mjs'
import { isSelfScopedRole } from '../domain/tenancy/roles.mjs'
import { findTenant } from '../domain/tenancy/tenant-directory.mjs'

/**
 * Locataire de l'enveloppe ; NOT_FOUND s'il est inconnu.
 * @param {import('../state/core-state.mjs').CoreState} state
 * @param {unknown} tenantId
 */
export function requireEnvelopeTenant(state, tenantId) {
  const tenant = findTenant(state, tenantId)
  refuseWhen(tenant === undefined, ERROR_CODES.NOT_FOUND)
  return /** @type {import('../domain/tenancy/tenant.mjs').TenantRecord} */ (tenant)
}

/**
 * Acteur membre du locataire, autorisé pour l'opération ; FORBIDDEN sinon.
 * @param {import('../domain/tenancy/tenant.mjs').TenantRecord} tenant
 * @param {string} operation
 * @param {unknown} actorId
 */
export function requireAuthorizedActor(tenant, operation, actorId) {
  const actor = findMember(tenant, actorId)
  refuseWhen(actor === undefined, ERROR_CODES.FORBIDDEN)
  const member = /** @type {import('../domain/tenancy/member.mjs').MemberRecord} */ (actor)
  refuseWhen(!isRoleAllowed(operation, member.role), ERROR_CODES.FORBIDDEN)
  return member
}

/**
 * Un `member` n'agit que pour lui-même : FORBIDDEN si `ownerId` n'est pas
 * l'acteur. Sans effet pour admin et staff.
 * @param {{ actor: import('../domain/tenancy/member.mjs').MemberRecord | null }} context
 * @param {unknown} ownerId
 */
export function requireSelfOrManager(context, ownerId) {
  const actor = context.actor
  if (!actor || !isSelfScopedRole(actor.role)) return
  refuseWhen(ownerId !== actor.memberId, ERROR_CODES.FORBIDDEN)
}
