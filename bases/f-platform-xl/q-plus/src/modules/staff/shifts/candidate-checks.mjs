/**
 * Common checks C1 to C8 of a candidate shift (§4), in the documented order.
 * `force` skips only C7 and C8.
 */

import { LABOUR_CONSTANTS } from '../rules/labour-rules.mjs';
import { STAFF_ERROR_CODES, failWhen } from '../shared/staff-errors.mjs';
import { hasSkill, isActiveEmployee } from '../employees/employee-record.mjs';
import { restIsSufficient } from './rest-rule.mjs';
import { measureShift, shiftsOverlap, totalWorkedMinutes } from './shift-metrics.mjs';

const { FAILED_PRECONDITION, OUT_OF_RANGE, CONFLICT, RESOURCE_EXHAUSTED } = STAFF_ERROR_CODES;

/**
 * @typedef {object} CandidateReview
 * @property {ShiftRecord} candidate
 * @property {EmployeeRecord} employee   employee of the candidate
 * @property {ShiftRecord[]} others      the employee's other shifts (modified one excluded)
 * @property {LabourRules} rules          current rules
 * @property {boolean} force
 */

/**
 * C1, C2: the employee can take the shift.
 * @param {CandidateReview} review
 */
export function checkEmployeeEligibility({ candidate, employee }) {
  failWhen(!isActiveEmployee(employee), FAILED_PRECONDITION, 'C1 inactive employee');
  failWhen(candidate.skill !== null && !hasSkill(employee, candidate.skill), FAILED_PRECONDITION, 'C2 skill');
}

/**
 * C3, C4, C5: the shift is well formed with respect to breaks and length.
 * @param {ShiftMetrics} metrics
 * @param {number} breakMinutes
 * @param {LabourRules} rules
 */
export function checkShiftShape(metrics, breakMinutes, rules) {
  const { breakRequiredAboveWorkedMinutes, minimumBreakMinutes } = LABOUR_CONSTANTS;
  failWhen(breakMinutes >= metrics.durationMinutes, OUT_OF_RANGE, 'C3 break too long');
  failWhen(metrics.durationMinutes > rules.max_shift_minutes, OUT_OF_RANGE, 'C4 shift too long');
  const breakMissing = metrics.workedMinutes > breakRequiredAboveWorkedMinutes && breakMinutes < minimumBreakMinutes;
  failWhen(breakMissing, OUT_OF_RANGE, 'C5 break required');
}

/**
 * C6, then (unless forced) C7 and C8, against the other shifts.
 * @param {ShiftMetrics} metrics
 * @param {ShiftMetrics[]} others
 * @param {LabourRules} rules
 * @param {boolean} force
 */
export function checkAgainstOtherShifts(metrics, others, rules, force) {
  failWhen(others.some((other) => shiftsOverlap(metrics, other)), CONFLICT, 'C6 overlap');
  if (force) {
    return;
  }
  failWhen(!restIsSufficient(metrics, others, rules.min_rest_minutes), FAILED_PRECONDITION, 'C7 rest');
  const sameWeek = others.filter((other) => other.week === metrics.week);
  const weekly = totalWorkedMinutes(sameWeek) + metrics.workedMinutes;
  failWhen(weekly > rules.max_weekly_minutes, RESOURCE_EXHAUSTED, 'C8 weekly maximum');
}

/**
 * Runs C1 to C8 and returns the candidate's metrics.
 * @param {CandidateReview} review
 * @returns {ShiftMetrics}
 */
export function reviewCandidate(review) {
  checkEmployeeEligibility(review);
  const metrics = measureShift(review.candidate);
  checkShiftShape(metrics, review.candidate.break_minutes, review.rules);
  checkAgainstOtherShifts(metrics, review.others.map(measureShift), review.rules, review.force);
  return metrics;
}
