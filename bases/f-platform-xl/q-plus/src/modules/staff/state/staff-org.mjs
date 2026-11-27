/**
 * State of one organisation: rules, employees and shifts, as plain JSON.
 */

import { createDefaultRules } from '../rules/labour-rules.mjs';
import { sortedByKey } from '../shared/text-order.mjs';
import { orderShifts } from '../shifts/shift-order.mjs';

/**
 * @typedef {object} StaffOrg
 * @property {LabourRules} rules
 * @property {Record<string, EmployeeRecord>} employees
 * @property {Record<string, ShiftRecord>} shifts
 */

/**
 * An organisation with default rules and nobody in it.
 * @returns {StaffOrg}
 */
export function createEmptyStaffOrg() {
  return { rules: createDefaultRules(), employees: {}, shifts: {} };
}

/**
 * @param {StaffOrg} orgState
 * @param {string} employeeId
 * @returns {EmployeeRecord | undefined}
 */
export function lookupEmployee(orgState, employeeId) {
  return Object.hasOwn(orgState.employees, employeeId) ? orgState.employees[employeeId] : undefined;
}

/**
 * @param {StaffOrg} orgState
 * @param {string} shiftId
 * @returns {ShiftRecord | undefined}
 */
export function lookupShift(orgState, shiftId) {
  return Object.hasOwn(orgState.shifts, shiftId) ? orgState.shifts[shiftId] : undefined;
}

/**
 * Every employee, by `employee_id` code points.
 * @param {StaffOrg} orgState
 * @returns {EmployeeRecord[]}
 */
export function employeesInIdOrder(orgState) {
  return sortedByKey(Object.values(orgState.employees), (employee) => employee.employee_id);
}

/**
 * Raw shift records of an employee (unordered).
 * @param {StaffOrg} orgState
 * @param {string} employeeId
 * @returns {ShiftRecord[]}
 */
export function shiftRecordsOf(orgState, employeeId) {
  return Object.values(orgState.shifts).filter((shift) => shift.employee_id === employeeId);
}

/**
 * Shift records of an employee other than the excluded one.
 * @param {StaffOrg} orgState
 * @param {string} employeeId
 * @param {string} excludedShiftId
 * @returns {ShiftRecord[]}
 */
export function otherShiftRecords(orgState, employeeId, excludedShiftId) {
  return shiftRecordsOf(orgState, employeeId).filter((shift) => shift.shift_id !== excludedShiftId);
}

/**
 * Shifts of an employee with their metrics, in shift order.
 * @param {StaffOrg} orgState
 * @param {string} employeeId
 * @returns {Array<{ shift: ShiftRecord, metrics: ShiftMetrics }>}
 */
export function orderedShiftsOf(orgState, employeeId) {
  return orderShifts(shiftRecordsOf(orgState, employeeId));
}

/**
 * Shifts of an employee whose start date lies in the ISO week, in order.
 * @param {StaffOrg} orgState
 * @param {string} employeeId
 * @param {string} week
 * @returns {Array<{ shift: ShiftRecord, metrics: ShiftMetrics }>}
 */
export function weekShiftsOf(orgState, employeeId, week) {
  return orderedShiftsOf(orgState, employeeId).filter((entry) => entry.metrics.week === week);
}
