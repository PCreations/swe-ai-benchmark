/**
 * add_member {member_id, role} (P4.R1, T70-05, T70-06) — admin.
 *
 * Après les contrôles d'acteur : member_id absent ou vide, ou rôle hors de
 * 'admin', 'staff', 'member' -> INVALID_ARGUMENT ; member_id = propriétaire
 * -> INVALID_ARGUMENT, sans effet. Crée le membre ou remplace son rôle.
 */
import { ERROR_CODES, refuseWhen } from '../../shared/errors.mjs'
import { parseArguments } from '../../contract/argument-schema.mjs'
import { ADD_MEMBER_ARGUMENTS } from '../../contract/operation-arguments.mjs'
import { enrollMember } from '../../domain/tenancy/membership.mjs'
import { isTenantOwner } from '../../domain/tenancy/tenant.mjs'
import { presentMemberRole } from '../presenters/tenancy-presenter.mjs'

/**
 * Exécute add_member.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runAddMember({ tenant, args }) {
  const { memberId, role } = parseArguments(args, ADD_MEMBER_ARGUMENTS)
  refuseWhen(isTenantOwner(tenant, memberId), ERROR_CODES.INVALID_ARGUMENT)
  return presentMemberRole(enrollMember(tenant, memberId, role))
}
