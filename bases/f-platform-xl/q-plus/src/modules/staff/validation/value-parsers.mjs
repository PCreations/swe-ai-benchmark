/**
 * Parsers of single argument values; each returns the normalised value or
 * raises `INVALID_ARGUMENT`.
 */

import { invalidArgument } from '../shared/staff-errors.mjs';
import { dedupeAndSort } from '../shared/text-order.mjs';
import { parseIsoDate } from '../time/gregorian.mjs';
import { mondayOfIsoWeek } from '../time/iso-weeks.mjs';
import { parseEndClock, parseStartClock } from '../time/local-clock.mjs';
import { isBoundedInteger, isSkillCode, isStaffIdentifier } from './value-shapes.mjs';

/** Maximum skills accepted before de-duplication. */
export const MAX_SKILLS = 10;

/**
 * Accepts a value when the predicate holds, raises otherwise.
 * @param {(value: unknown) => boolean} predicate
 * @param {string} what
 * @returns {(value: unknown) => unknown}
 */
export function acceptWhen(predicate, what) {
  return (value) => {
    if (!predicate(value)) {
      invalidArgument(`invalid ${what}`);
    }
    return value;
  };
}

/** Identifier parser. */
export const parseStaffIdentifier = acceptWhen(isStaffIdentifier, 'identifier');

/** Calendar date parser (keeps the text). */
export const parseStaffDate = acceptWhen((value) => parseIsoDate(value) !== null, 'date');

/** Start time parser (keeps the text). */
export const parseStartTime = acceptWhen((value) => parseStartClock(value) !== null, 'start time');

/** End time parser (keeps the text, `'24:00'` allowed). */
export const parseEndTime = acceptWhen((value) => parseEndClock(value) !== null, 'end time');

/** Existing ISO week parser (keeps the text). */
export const parseIsoWeek = acceptWhen((value) => mondayOfIsoWeek(value) !== null, 'week');

/** Skill parser. */
export const parseSkill = acceptWhen(isSkillCode, 'skill');

/** Boolean parser. */
export const parseFlag = acceptWhen((value) => typeof value === 'boolean', 'boolean');

/**
 * Integer parser with inclusive bounds.
 * @param {number} min
 * @param {number} max
 * @returns {(value: unknown) => unknown}
 */
export function boundedInteger(min, max) {
  return acceptWhen((value) => isBoundedInteger(value, min, max), 'integer');
}

/**
 * Enumeration parser.
 * @param {readonly string[]} allowed
 * @returns {(value: unknown) => unknown}
 */
export function oneOf(allowed) {
  return acceptWhen((value) => allowed.includes(value), 'enumeration value');
}

/**
 * Skill list: 0..10 skills, de-duplicated and sorted.
 * @param {unknown} value
 * @returns {string[]}
 */
export function parseSkillList(value) {
  if (!Array.isArray(value) || value.length > MAX_SKILLS || !value.every(isSkillCode)) {
    invalidArgument('invalid skills');
  }
  return dedupeAndSort(value);
}
