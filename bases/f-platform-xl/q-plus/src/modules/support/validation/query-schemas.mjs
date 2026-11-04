/**
 * Argument schemas of the organisation-wide operations (§8.9 to §8.11).
 */

import { parseCivilDate } from '../time/civil-calendar.mjs';
import { PRIORITIES, STATUSES } from '../tickets/ticket-vocabulary.mjs';
import {
  enumParser,
  integerParser,
  parseBooleanValue,
  parseDateValue,
  parseIdentifierValue,
} from './field-parsers.mjs';
import { optionalField, requiredField } from './field-specs.mjs';

/** Default and bounds of a page size. */
export const PAGE_LIMIT = Object.freeze({ min: 1, max: 100, fallback: 20 });

const QUERY_ORG_FIELD = requiredField(parseIdentifierValue);

/** `support.run_escalations` */
export const RUN_ESCALATIONS_SCHEMA = Object.freeze({ fields: { org: QUERY_ORG_FIELD } });

/** `support.list_tickets`; absent filters are `undefined`. */
export const LIST_TICKETS_SCHEMA = Object.freeze({
  fields: {
    org: QUERY_ORG_FIELD,
    status: optionalField(enumParser(STATUSES)),
    priority: optionalField(enumParser(PRIORITIES)),
    assignee: optionalField(parseIdentifierValue),
    breached: optionalField(parseBooleanValue),
    limit: optionalField(integerParser(PAGE_LIMIT.min, PAGE_LIMIT.max), PAGE_LIMIT.fallback),
    cursor: optionalField(parseIdentifierValue),
  },
});

/** `support.metrics`; cross constraint `from <= to`. */
export const METRICS_SCHEMA = Object.freeze({
  fields: {
    org: QUERY_ORG_FIELD,
    from: requiredField(parseDateValue),
    to: requiredField(parseDateValue),
  },
  crossChecks: [(values) => parseCivilDate(values.from) <= parseCivilDate(values.to)],
});
