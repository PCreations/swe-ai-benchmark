import { createModule as createReports } from '../../../src/modules/reports/index.mjs';

/**
 * Test doubles of the read `api` of inventory (§9.2), support (§9), staff (§9)
 * and ledger (§6), following their documentation, fed with literal data.
 * Each double records its calls so the tests can check the contract used.
 */

export function createDoubles(data = {}) {
  const calls = [];
  const record = (name, args) => calls.push([name, ...args]);
  const inventory = {
    listCategories: (...args) => (record('listCategories', args), data.categories ?? []),
    itemValues: (...args) => (record('itemValues', args), (data.itemValues ?? (() => []))(...args)),
    listMovements: (...args) => (record('listMovements', args), data.movements ?? []),
    getItem: (...args) => (record('getItem', args), (data.items ?? []).includes(args[1]) ? { item_id: args[1] } : null),
  };
  const support = { orgs: () => [], tickets: (...args) => (record('tickets', args), data.tickets ?? []) };
  const staff = {
    orgs: () => [],
    employees: (...args) => (record('employees', args), data.employees ?? []),
    weeklyHours: (...args) => (record('weeklyHours', args), data.weeklyHours ?? []),
  };
  const ledger = {
    accounts: (...args) => (record('accounts', args), data.accounts ?? []),
    balanceAt: (...args) => (record('balanceAt', args), (data.balanceAt ?? (() => 0))(...args)),
    periodBalances: (...args) => (record('periodBalances', args), data.periodBalances ?? []),
  };
  const apis = { inventory, support, staff, ledger };
  const reports = createReports({ initialState: undefined, markDirty() {}, resolveModule: (id) => apis[id] });
  const call = (op, args, at = '2026-11-15T12:00:00Z') => reports.handlers[op](args, { id: 'r', period: null, at, op, args });
  return { calls, call, reports };
}

/** A ticket as rendered by support `api.tickets`. */
export function ticket(fields) {
  return {
    ticket_id: 'T', requester: 'r', status: 'open', priority: 'normal', assignee: null, escalation_level: 0,
    created_at: '2026-11-02T08:00:00Z', first_response_at: null, resolved_at: null,
    first_response: { due: null, state: 'running' },
    resolution: { due: null, state: 'running', elapsed_minutes: 0 },
    sla_met: true,
    ...fields,
  };
}
