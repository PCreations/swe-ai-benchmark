/**
 * `audit.count` (§6.5).
 */
import { countResponse } from '../format/audit-responses.mjs';
import { filterRetainedEvents } from '../query/event-filter.mjs';
import { topGroups } from '../query/grouping.mjs';
import { buildCountPlan } from '../query/query-plan.mjs';
import { parseAuditArguments } from '../validation/argument-parser.mjs';
import { COUNT_SCHEMA } from '../validation/schemas/read-schemas.mjs';
import { ensureInstantRange } from './range-guards.mjs';

/**
 * Grouped counts of the filtered events.
 * @param {AuditStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function countEventsService(store, args) {
  const plan = buildCountPlan(parseAuditArguments(args, COUNT_SCHEMA));
  ensureInstantRange(plan.filters);
  const matching = filterRetainedEvents(store.read(plan.org), plan.filters);
  return countResponse(plan.groupBy, matching.length, topGroups(matching, plan.groupBy, plan.top));
}
