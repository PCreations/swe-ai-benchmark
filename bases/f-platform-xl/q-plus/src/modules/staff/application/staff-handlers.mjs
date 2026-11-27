/**
 * Operation name -> service, with documented errors turned into failure
 * responses.
 */

import { isStaffError, staffFailure } from '../shared/staff-errors.mjs';
import { deactivateEmployee, hireEmployee, updateEmployee } from './employee-commands.mjs';
import { getEmployee, listEmployees } from './employee-queries.mjs';
import { isDocumentedStaffError } from './operation-catalog.mjs';
import { timesheet, violations, weekSchedule } from './report-queries.mjs';
import { getRules, setRules } from './rules-service.mjs';
import { addShift, updateShift } from './shift-commands.mjs';
import { reassignShift, removeShift } from './shift-transfers.mjs';
import { StaffContext } from './staff-context.mjs';

/** The 14 documented operations. */
export const STAFF_OPERATIONS = Object.freeze({
  'staff.set_rules': setRules,
  'staff.get_rules': getRules,
  'staff.hire': hireEmployee,
  'staff.update_employee': updateEmployee,
  'staff.deactivate': deactivateEmployee,
  'staff.get_employee': getEmployee,
  'staff.list_employees': listEmployees,
  'staff.add_shift': addShift,
  'staff.update_shift': updateShift,
  'staff.reassign_shift': reassignShift,
  'staff.remove_shift': removeShift,
  'staff.week_schedule': weekSchedule,
  'staff.timesheet': timesheet,
  'staff.violations': violations,
});

/**
 * Runs one operation; a documented refusal becomes `{ ok: false }`, any
 * other exception (including an undocumented code) propagates.
 * @param {string} operation
 * @param {{ store: StaffStore, markDirty: () => void }} wiring
 * @param {unknown} args
 * @param {object} request
 * @returns {object}
 */
export function executeStaffOperation(operation, wiring, args, request) {
  try {
    const context = new StaffContext(wiring.store, wiring.markDirty, request);
    return STAFF_OPERATIONS[operation](context, args);
  } catch (error) {
    if (isStaffError(error) && isDocumentedStaffError(operation, error.code)) {
      return staffFailure(error);
    }
    throw error;
  }
}

/**
 * @param {StaffStore} store
 * @param {() => void} markDirty
 * @returns {Record<string, (args: unknown, request: object) => object>}
 */
export function buildStaffHandlers(store, markDirty) {
  const wiring = { store, markDirty };
  const handlers = {};
  for (const operation of Object.keys(STAFF_OPERATIONS)) {
    handlers[operation] = (args, request) => executeStaffOperation(operation, wiring, args, request);
  }
  return handlers;
}
