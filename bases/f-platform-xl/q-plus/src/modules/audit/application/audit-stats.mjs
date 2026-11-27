/**
 * `audit.stats` (§6.13).
 */
import { compareByCodePoints } from '../domain/compare.mjs';
import { toHoldView } from '../domain/legal-hold.mjs';
import { statsResponse } from '../format/governance-responses.mjs';
import { parseAuditArguments } from '../validation/argument-parser.mjs';
import { ORG_ONLY_SCHEMA } from '../validation/schemas/governance-schemas.mjs';

/**
 * Hold views sorted by hold id (code points).
 * @param {OrganizationLog} log
 * @returns {object[]}
 */
export function sortedHoldViews(log) {
  return [...log.holds.values()]
    .sort((left, right) => compareByCodePoints(left.hold_id, right.hold_id))
    .map((hold) => toHoldView(hold));
}

/**
 * Summary of an organisation log.
 * @param {AuditStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function auditStatsService(store, args) {
  const { org } = parseAuditArguments(args, ORG_ONLY_SCHEMA);
  const log = store.read(org);
  return statsResponse(org, log, sortedHoldViews(log));
}
