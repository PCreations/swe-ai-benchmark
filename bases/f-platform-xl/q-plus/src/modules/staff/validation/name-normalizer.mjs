/**
 * Normalisation of an employee name (§2.4).
 */

import { invalidArgument } from '../shared/staff-errors.mjs';

const NAME_BLANKS = /[\t\n\r ]+/g;
const NAME_CONTROLS = /[\u0000-\u001F\u007F]/;

/** Bounds of a name, in code points after normalisation. */
export const NAME_LENGTH = Object.freeze({ min: 1, max: 100 });

/**
 * NFC, blank runs collapsed to one space, edges trimmed, controls refused,
 * length 1..100 code points.
 * @param {unknown} raw
 * @returns {string}
 */
export function normalizeEmployeeName(raw) {
  if (typeof raw !== 'string') {
    invalidArgument('name must be a string');
  }
  const name = raw.normalize('NFC').replace(NAME_BLANKS, ' ').replace(/^ | $/g, '');
  if (NAME_CONTROLS.test(name)) {
    invalidArgument('control character in name');
  }
  const length = Array.from(name).length;
  if (length < NAME_LENGTH.min || length > NAME_LENGTH.max) {
    invalidArgument('name length');
  }
  return name;
}
