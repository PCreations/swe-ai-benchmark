/**
 * Argument schemas of the shift operations (§7).
 */

import { atLeastOneOf } from './argument-check.mjs';
import { mandatory, optional, optionalNullable } from './argument-fields.mjs';
import {
  boundedInteger,
  parseEndTime,
  parseFlag,
  parseSkill,
  parseStaffDate,
  parseStaffIdentifier,
  parseStartTime,
} from './value-parsers.mjs';

/** Bounds of an unpaid break, in minutes. */
export const BREAK_BOUNDS = Object.freeze({ min: 0, max: 180 });

const SHIFT_KEY = Object.freeze({
  org: mandatory(parseStaffIdentifier),
  shift_id: mandatory(parseStaffIdentifier),
});
const parseBreak = boundedInteger(BREAK_BOUNDS.min, BREAK_BOUNDS.max);
const FORCE_FIELD = optional(parseFlag, false);
const EDITABLE_SHIFT_FIELDS = Object.freeze(['date', 'start', 'end', 'break_minutes', 'skill']);

/** `staff.add_shift` */
export const ADD_SHIFT_ARGS = Object.freeze({
  fields: {
    ...SHIFT_KEY,
    employee_id: mandatory(parseStaffIdentifier),
    date: mandatory(parseStaffDate),
    start: mandatory(parseStartTime),
    end: mandatory(parseEndTime),
    break_minutes: optional(parseBreak, 0),
    skill: optionalNullable(parseSkill, null),
    force: FORCE_FIELD,
  },
});

/**
 * `staff.update_shift`: absent fields are `undefined` (kept); `skill: null`
 * removes the requirement; `force` alone is not enough.
 */
export const UPDATE_SHIFT_ARGS = Object.freeze({
  fields: {
    ...SHIFT_KEY,
    date: optional(parseStaffDate),
    start: optional(parseStartTime),
    end: optional(parseEndTime),
    break_minutes: optional(parseBreak),
    skill: optionalNullable(parseSkill),
    force: FORCE_FIELD,
  },
  constraints: [atLeastOneOf(EDITABLE_SHIFT_FIELDS)],
});

/** `staff.reassign_shift` */
export const REASSIGN_SHIFT_ARGS = Object.freeze({
  fields: { ...SHIFT_KEY, employee_id: mandatory(parseStaffIdentifier), force: FORCE_FIELD },
});

/** `staff.remove_shift` */
export const REMOVE_SHIFT_ARGS = Object.freeze({ fields: { ...SHIFT_KEY } });
