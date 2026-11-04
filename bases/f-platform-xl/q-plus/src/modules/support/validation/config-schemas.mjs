/**
 * Argument schemas of the configuration operations (§7).
 */

import { PRIORITIES } from '../tickets/ticket-vocabulary.mjs';
import { enumParser, integerParser, parseDateValue, parseIdentifierValue } from './field-parsers.mjs';
import { optionalField, requiredField } from './field-specs.mjs';
import { parseWorkingHours } from './hours-parser.mjs';
import { normalizeLineText } from './text-normalization.mjs';

/** Bounds of the fixed UTC offset, in minutes. */
export const OFFSET_BOUNDS = Object.freeze({ min: -720, max: 840 });

/** Bounds of an SLA target, in business minutes. */
export const SLA_TARGET_BOUNDS = Object.freeze({ min: 15, max: 60000 });

const CONFIG_ORG_FIELD = requiredField(parseIdentifierValue);
const DATE_FIELD = requiredField(parseDateValue);
const SLA_TARGET_FIELD = requiredField(integerParser(SLA_TARGET_BOUNDS.min, SLA_TARGET_BOUNDS.max));

/** `support.set_calendar` */
export const SET_CALENDAR_SCHEMA = Object.freeze({
  fields: {
    org: CONFIG_ORG_FIELD,
    utc_offset_minutes: requiredField(integerParser(OFFSET_BOUNDS.min, OFFSET_BOUNDS.max)),
    hours: requiredField(parseWorkingHours),
  },
});

/** `support.add_holiday` */
export const ADD_HOLIDAY_SCHEMA = Object.freeze({
  fields: {
    org: CONFIG_ORG_FIELD,
    date: DATE_FIELD,
    label: optionalField((value) => normalizeLineText(value, 0, 100), ''),
  },
});

/** `support.remove_holiday` */
export const REMOVE_HOLIDAY_SCHEMA = Object.freeze({
  fields: { org: CONFIG_ORG_FIELD, date: DATE_FIELD },
});

/** `support.set_sla_policy` */
export const SET_SLA_POLICY_SCHEMA = Object.freeze({
  fields: {
    org: CONFIG_ORG_FIELD,
    priority: requiredField(enumParser(PRIORITIES)),
    first_response_minutes: SLA_TARGET_FIELD,
    resolution_minutes: SLA_TARGET_FIELD,
  },
  crossChecks: [(values) => values.first_response_minutes <= values.resolution_minutes],
});

/** `support.get_calendar` */
export const GET_CALENDAR_SCHEMA = Object.freeze({
  fields: { org: CONFIG_ORG_FIELD },
});
