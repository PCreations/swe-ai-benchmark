/**
 * Réponses des opérations de locataire et de membre (P3.R1, P4.R1, P7.R2,
 * P9.R1).
 */
import { successResponse } from '../../shared/results.mjs'

/**
 * create_tenant : { ok, tenant_id }.
 * @param {import('../../domain/tenancy/tenant.mjs').TenantRecord} tenant
 */
export function presentTenantCreated(tenant) {
  return successResponse({ tenant_id: tenant.tenantId })
}

/**
 * set_timezone : { ok, tenant_id, timezone }.
 * @param {import('../../domain/tenancy/tenant.mjs').TenantRecord} tenant
 */
export function presentTenantTimezone(tenant) {
  return successResponse({ tenant_id: tenant.tenantId, timezone: tenant.timezone })
}

/**
 * add_member : { ok, member_id, role }.
 * @param {import('../../domain/tenancy/member.mjs').MemberRecord} member
 */
export function presentMemberRole(member) {
  return successResponse({ member_id: member.memberId, role: member.role })
}

/**
 * set_tier : { ok, member_id, tier }.
 * @param {import('../../domain/tenancy/member.mjs').MemberRecord} member
 */
export function presentMemberTier(member) {
  return successResponse({ member_id: member.memberId, tier: member.tier })
}
