/**
 * Entry point of the `staff` module: personnel, shifts under labour rules,
 * weekly schedule, payroll and violations. No dependency on other modules.
 *
 * Layers, from the outside in:
 * - `application/`: one service per operation, wired by `staff-handlers`,
 *   plus the read-only `api` for the reports module;
 * - `validation/`: argument schemas, always the first check;
 * - `employees/`, `shifts/`, `rules/`, `payroll/`, `planning/`,
 *   `compliance/`: the domain (records, checks C1 to C8, pay, schedule,
 *   violations);
 * - `format/`: response views; `state/`: store, snapshot codec, mutators;
 * - `time/`, `shared/`: calendar arithmetic and small utilities.
 */

import { createStaffApi } from './application/staff-api.mjs';
import { buildStaffHandlers } from './application/staff-handlers.mjs';
import { StaffStore } from './state/staff-store.mjs';

/**
 * @param {{ initialState?: unknown, markDirty: () => void, resolveModule?: Function }} context
 * @returns {{ id: string, handlers: object, snapshot: () => object, api: object }}
 */
export function createModule(context) {
  const store = new StaffStore(context.initialState);
  return {
    id: 'staff',
    handlers: buildStaffHandlers(store, () => context.markDirty()),
    snapshot: () => store.snapshot(),
    api: createStaffApi(store),
  };
}
