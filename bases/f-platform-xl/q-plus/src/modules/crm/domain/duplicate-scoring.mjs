/**
 * Duplicate score of a pair of contacts (doc §5.7). Computed on the current values of the
 * contacts; symmetric; capped at 100.
 */
import { emailKeyOfValue } from '../normalization/email-key.mjs';
import { nameCriterionOf } from './name-matching.mjs';

/** Points of every criterion; the table order is the order of `reasons`. */
export const DUPLICATE_POINTS = Object.freeze({
  email: 50,
  phone: 40,
  name: 30,
  name_swapped: 20,
  last_name_initial: 15,
  last_name: 10,
  company: 10,
});

/** Order of the reasons in a result. */
const REASON_ORDER = Object.freeze(Object.keys(DUPLICATE_POINTS));

/** Maximum score. */
const SCORE_CAP = 100;

/** Level thresholds. */
const HIGH_LEVEL_MIN = 80;
const MEDIUM_LEVEL_MIN = 50;

/**
 * @typedef {{ score: number, level: string, reasons: string[] }} DuplicateAssessment
 */

/** Both values are set and equal. */
function bothSetAndEqual(left, right) {
  return left !== null && right !== null && left === right;
}

/** Both e-mails are set and have the same duplicate key. */
function sameEmailKey(a, b) {
  return a.email !== null && b.email !== null && emailKeyOfValue(a.email) === emailKeyOfValue(b.email);
}

/**
 * Codes of the criteria met by a pair, in table order.
 * @param {ContactRecord} a
 * @param {ContactRecord} b
 * @returns {string[]}
 */
export function duplicateReasons(a, b) {
  const met = new Set();
  if (sameEmailKey(a, b)) {
    met.add('email');
  }
  if (bothSetAndEqual(a.phone, b.phone)) {
    met.add('phone');
  }
  met.add(nameCriterionOf(a, b));
  if (bothSetAndEqual(a.company_id, b.company_id)) {
    met.add('company');
  }
  return REASON_ORDER.filter((code) => met.has(code));
}

/**
 * Level of a score: `high` from 80, `medium` from 50, otherwise `low`.
 * @param {number} score
 * @returns {'high' | 'medium' | 'low'}
 */
export function duplicateLevel(score) {
  if (score >= HIGH_LEVEL_MIN) {
    return 'high';
  }
  return score >= MEDIUM_LEVEL_MIN ? 'medium' : 'low';
}

/**
 * Scores a pair of contacts.
 * @param {ContactRecord} a
 * @param {ContactRecord} b
 * @returns {DuplicateAssessment}
 */
export function assessDuplicate(a, b) {
  const reasons = duplicateReasons(a, b);
  const raw = reasons.reduce((total, code) => total + DUPLICATE_POINTS[code], 0);
  const score = Math.min(raw, SCORE_CAP);
  return { score, level: duplicateLevel(score), reasons };
}
