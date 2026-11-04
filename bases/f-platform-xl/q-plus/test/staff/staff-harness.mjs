import { createModule } from '../../src/modules/staff/index.mjs';

/** A staff module instance with a dirty counter. */
export function newStaff(initialState) {
  const tracker = { dirty: 0 };
  const module = createModule({
    initialState,
    markDirty() {
      tracker.dirty += 1;
    },
    resolveModule() {
      throw new Error('staff has no dependency');
    },
  });
  return { module, tracker };
}

/** Sends one operation. */
export function call(module, op, args, at = '2026-11-01T08:00:00Z') {
  return module.handlers[op](args, { id: 'r', period: 'p', at, op, args });
}

/** Reloads a module from a JSON round trip of its snapshot. */
export function reloadStaff(module) {
  return newStaff(JSON.parse(JSON.stringify(module.snapshot()))).module;
}

/** Hires an employee with defaults. */
export function hire(module, employeeId, extra = {}) {
  return call(module, 'staff.hire', {
    org: 'acme',
    employee_id: employeeId,
    name: `Employee ${employeeId}`,
    contract_minutes: 2100,
    hourly_rate_cents: 1500,
    ...extra,
  });
}

/** Adds a shift with defaults. */
export function shift(module, shiftId, employeeId, date, start, end, extra = {}) {
  return call(module, 'staff.add_shift', { org: 'acme', shift_id: shiftId, employee_id: employeeId, date, start, end, ...extra });
}
