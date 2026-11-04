/**
 * The shift record (§3.3), stored as plain JSON with its texts as supplied.
 */

/**
 * @typedef {object} ShiftRecord
 * @property {string} shift_id
 * @property {string} employee_id
 * @property {string} date   day of start
 * @property {string} start  'HH:MM'
 * @property {string} end    'HH:MM' or '24:00'
 * @property {number} break_minutes
 * @property {string | null} skill
 * @property {boolean} forced
 */

/** Fields `update_shift` may replace. */
export const EDITABLE_SHIFT_KEYS = Object.freeze(['date', 'start', 'end', 'break_minutes', 'skill']);

/**
 * Builds a shift record from validated `add_shift` arguments.
 * @param {Record<string, unknown>} input
 * @returns {ShiftRecord}
 */
export function createShiftRecord(input) {
  return {
    shift_id: input.shift_id,
    employee_id: input.employee_id,
    date: input.date,
    start: input.start,
    end: input.end,
    break_minutes: input.break_minutes,
    skill: input.skill,
    forced: input.force,
  };
}

/**
 * A copy of the shift with the supplied fields replaced (`undefined` keeps
 * the current value; `skill: null` removes the requirement).
 * @param {ShiftRecord} shift
 * @param {Record<string, unknown>} changes
 * @returns {ShiftRecord}
 */
export function shiftWithChanges(shift, changes) {
  const candidate = { ...shift };
  for (const key of EDITABLE_SHIFT_KEYS) {
    if (changes[key] !== undefined) {
      candidate[key] = changes[key];
    }
  }
  return candidate;
}
