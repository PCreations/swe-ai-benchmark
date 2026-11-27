/**
 * `audit.purge` (§6.10).
 */
import { auditFailedPrecondition } from '../errors/audit-error.mjs';
import { dropRetainedPrefix } from '../domain/organization-log.mjs';
import { planPurge } from '../domain/purge-plan.mjs';
import { isRetentionEnabled } from '../domain/retention-policy.mjs';
import { purgeResponse } from '../format/governance-responses.mjs';
import { parseAuditArguments } from '../validation/argument-parser.mjs';
import { ORG_ONLY_SCHEMA } from '../validation/schemas/governance-schemas.mjs';

/**
 * Check 2: a retention must be set.
 * @param {OrganizationLog} log
 */
export function ensureRetentionSet(log) {
  if (!isRetentionEnabled(log.retentionDays)) {
    throw auditFailedPrecondition('no retention is set');
  }
}

/**
 * Purges the oldest retained events beyond the retention, stopping at frozen events.
 * @param {AuditStore} store
 * @param {unknown} args
 * @param {{at: string}} request
 * @returns {object}
 */
export function purgeService(store, args, request) {
  const { org } = parseAuditArguments(args, ORG_ONLY_SCHEMA);
  const log = store.read(org);
  ensureRetentionSet(log);
  const plan = planPurge(log, request.at);
  dropRetainedPrefix(log, plan.count);
  return purgeResponse(plan, log);
}
