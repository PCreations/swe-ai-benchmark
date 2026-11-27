/**
 * set_timezone {timezone} (P9.R1) — admin.
 *
 * timezone vaut exactement 'UTC' ou 'Europe/Paris', sinon INVALID_ARGUMENT
 * sans effet. Aucun instant ni montant déjà fixé ne change.
 */
import { parseArguments } from '../../contract/argument-schema.mjs'
import { SET_TIMEZONE_ARGUMENTS } from '../../contract/operation-arguments.mjs'
import { changeTenantTimezone } from '../../domain/tenancy/tenant.mjs'
import { presentTenantTimezone } from '../presenters/tenancy-presenter.mjs'

/**
 * Exécute set_timezone.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runSetTimezone({ tenant, args }) {
  const { timezone } = parseArguments(args, SET_TIMEZONE_ARGUMENTS)
  changeTenantTimezone(tenant, timezone)
  return presentTenantTimezone(tenant)
}
