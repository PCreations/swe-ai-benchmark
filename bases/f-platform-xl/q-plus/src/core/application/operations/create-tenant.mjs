/**
 * create_tenant {tenant_id, owner_id} (P3.R1, T70-04).
 *
 * Sans contrôle de locataire ni d'acteur. Contrôles : tenant_id ou owner_id
 * absent, vide ou non chaîne -> INVALID_ARGUMENT ; tenant_id déjà pris
 * (y compris 'default') -> ALREADY_EXISTS. Le propriétaire devient admin.
 */
import { parseArguments } from '../../contract/argument-schema.mjs'
import { CREATE_TENANT_ARGUMENTS } from '../../contract/operation-arguments.mjs'
import { registerTenant } from '../../domain/tenancy/tenant-directory.mjs'
import { presentTenantCreated } from '../presenters/tenancy-presenter.mjs'

/**
 * Exécute create_tenant.
 * @param {{ state: import('../../state/core-state.mjs').CoreState, args: Record<string, unknown> }} context
 */
export function runCreateTenant({ state, args }) {
  const { tenantId, ownerId } = parseArguments(args, CREATE_TENANT_ARGUMENTS)
  return presentTenantCreated(registerTenant(state, tenantId, ownerId))
}
