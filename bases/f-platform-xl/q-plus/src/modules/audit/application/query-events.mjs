/**
 * `audit.query` (§6.4).
 */
import { queryResponse } from '../format/audit-responses.mjs';
import { filterRetainedEvents } from '../query/event-filter.mjs';
import { buildQueryPlan } from '../query/query-plan.mjs';
import { orderEvents, pageOfEvents } from '../query/seq-pagination.mjs';
import { parseAuditArguments } from '../validation/argument-parser.mjs';
import { QUERY_SCHEMA } from '../validation/schemas/read-schemas.mjs';
import { ensureInstantRange } from './range-guards.mjs';

/**
 * Filtered, ordered and paginated events.
 * @param {AuditStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function queryEventsService(store, args) {
  const plan = buildQueryPlan(parseAuditArguments(args, QUERY_SCHEMA));
  ensureInstantRange(plan.filters);
  const matching = filterRetainedEvents(store.read(plan.org), plan.filters);
  return queryResponse(pageOfEvents(orderEvents(matching, plan.order), plan));
}
