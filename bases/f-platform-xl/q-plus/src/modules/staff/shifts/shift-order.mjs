/**
 * Order of an employee's shifts (§3.3): `a` ascending, then `shift_id`.
 */

import { compareByCodePoints } from '../shared/text-order.mjs';
import { measureShift } from './shift-metrics.mjs';

/**
 * @param {ShiftMetrics} left
 * @param {ShiftMetrics} right
 * @returns {number}
 */
export function compareShiftMetrics(left, right) {
  return left.startMinute - right.startMinute || compareByCodePoints(left.shiftId, right.shiftId);
}

/**
 * Shift records paired with their metrics, in shift order.
 * @param {ShiftRecord[]} shifts
 * @returns {Array<{ shift: ShiftRecord, metrics: ShiftMetrics }>}
 */
export function orderShifts(shifts) {
  return shifts
    .map((shift) => ({ shift, metrics: measureShift(shift) }))
    .sort((x, y) => compareShiftMetrics(x.metrics, y.metrics));
}

