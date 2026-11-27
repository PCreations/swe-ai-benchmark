import assert from 'node:assert/strict';
import { createModule as createInventory } from '../../../src/modules/inventory/index.mjs';
import { createModule as createLedger } from '../../../src/modules/ledger/index.mjs';
import { createModule as createReports } from '../../../src/modules/reports/index.mjs';
import { createModule as createStaff } from '../../../src/modules/staff/index.mjs';
import { createModule as createSupport } from '../../../src/modules/support/index.mjs';

/**
 * A process-like world made of the real Q+ modules read by `reports`, plus
 * `reports` itself, fed with the data of reports doc §7.1 (org `acme`).
 */

export const DOC_AT = '2026-11-15T12:00:00Z';

const FACTORIES = { inventory: createInventory, support: createSupport, staff: createStaff, ledger: createLedger };

export function createWorld(reportsState) {
  const modules = {};
  const resolveModule = (id) => modules[id].api;
  for (const [id, factory] of Object.entries(FACTORIES)) {
    modules[id] = factory({ initialState: undefined, markDirty() {}, resolveModule });
  }
  modules.reports = createReports({ initialState: reportsState, markDirty() {}, resolveModule });
  const call = (op, args, at = DOC_AT) => {
    const moduleId = op.split('.')[0];
    return modules[moduleId].handlers[op](args, { id: 'r', period: null, at, op, args });
  };
  const must = (op, args, at) => {
    const response = call(op, args, at);
    assert.equal(response.ok, true, `${op} ${JSON.stringify(args)} -> ${JSON.stringify(response)}`);
    return response;
  };
  return { modules, resolveModule, call, must };
}

export function feedInventory(must) {
  const org = 'acme';
  const at = '2026-01-05T09:00:00Z';
  must('inventory.create_category', { org, category_id: 'IT', name: 'Informatique', method: 'declining', useful_life_months: 60 }, at);
  must('inventory.create_category', { org, category_id: 'IT-LAP', name: 'Portables', parent_id: 'IT', method: 'linear', useful_life_months: 36 }, at);
  must('inventory.create_category', { org, category_id: 'FURN', name: 'Mobilier', method: 'linear', useful_life_months: 120 }, at);
  const created = '2026-01-10T10:00:00Z';
  must('inventory.create_item', { org, item_id: 'EQ-1', name: 'Serveur', category_id: 'IT', cost_cents: 1200000, in_service_date: '2025-03-15', location: 'dc1' }, created);
  must('inventory.create_item', { org, item_id: 'EQ-2', name: 'Bureaux', category_id: 'FURN', cost_cents: 250000, salvage_cents: 10000, in_service_date: '2024-01-31', quantity: 20, location: 'HQ' }, created);
  must('inventory.create_item', { org, item_id: 'EQ-3', name: 'Portables', category_id: 'IT-LAP', cost_cents: 180000, in_service_date: '2025-11-02', quantity: 3, location: 'HQ' }, created);
  must('inventory.create_item', { org, item_id: 'EQ-4', name: 'Chaise', category_id: 'FURN', cost_cents: 0, method: 'none', in_service_date: '2026-01-02', location: 'ANNEX' }, created);
  must('inventory.record_movement', { org, item_id: 'EQ-2', kind: 'transfer', quantity: 5, location: 'HQ', to_location: 'annex' }, '2026-01-11T08:00:00Z');
  must('inventory.record_movement', { org, item_id: 'EQ-2', kind: 'adjustment', quantity: 14, location: 'HQ' }, '2026-02-03T08:00:00Z');
  must('inventory.record_movement', { org, item_id: 'EQ-3', kind: 'receipt', quantity: 2, location: 'HQ' }, '2026-02-04T08:00:00Z');
  must('inventory.record_movement', { org, item_id: 'EQ-3', kind: 'issue', quantity: 1, location: 'HQ' }, '2026-02-05T08:00:00Z');
  must('inventory.dispose_item', { org, item_id: 'EQ-4', disposal_date: '2026-02-28' }, '2026-03-01T08:00:00Z');
}

export function feedLedger(must) {
  const org = 'acme';
  const at = '2026-01-02T09:00:00Z';
  const accounts = [['101', 'Capital', 'equity'], ['401', 'Fournisseurs', 'liability'], ['512', 'Banque', 'asset'],
    ['606', 'Achats non stockés', 'expense'], ['706', 'Prestations de services', 'revenue']];
  for (const [code, name, type] of accounts) must('ledger.create_account', { org, code, name, type }, at);
  const entry = (entryId, date, debit, credit, amount, post) => must('ledger.create_entry', {
    org, entry_id: entryId, date, post,
    lines: [{ account: debit, side: 'debit', amount }, { account: credit, side: 'credit', amount }],
  }, `${date}T10:00:00Z`);
  entry('E1', '2026-01-03', '512', '101', 1000000, true);
  entry('E2', '2026-02-10', '512', '706', 120050, true);
  entry('E3', '2026-03-02', '606', '401', 4500, true);
  entry('E4', '2026-03-05', '606', '512', 999, false);
}

export function feedSupport(must) {
  const org = 'acme';
  const open = (ticketId, priority, at) => must('support.open_ticket', { org, ticket_id: ticketId, title: `Ticket ${ticketId}`, requester: `client-${ticketId}`, priority }, at);
  open('T-0', 'normal', '2026-10-20T08:10:00Z');
  must('support.transition', { org, ticket_id: 'T-0', to: 'cancelled' }, '2026-10-30T18:00:00Z');
  open('T-1', 'high', '2026-11-02T08:00:00Z');
  must('support.assign', { org, ticket_id: 'T-1', assignee: 'agent7' }, '2026-11-02T08:00:00Z');
  must('support.comment', { org, ticket_id: 'T-1', author: 'agent7', author_kind: 'agent', body: 'Bonjour' }, '2026-11-02T09:00:00Z');
  must('support.transition', { org, ticket_id: 'T-1', to: 'resolved' }, '2026-11-02T10:00:00Z');
  open('T-2', 'low', '2026-11-03T08:00:00Z');
  open('T-3', 'urgent', '2026-11-03T08:00:00Z');
  must('support.assign', { org, ticket_id: 'T-3', assignee: 'agent2' }, '2026-11-03T08:00:00Z');
}

export function feedStaff(must) {
  const org = 'acme';
  const at = '2026-10-01T09:00:00Z';
  must('staff.hire', { org, employee_id: 'E1', name: 'Zoé "La" Martin,', contract_minutes: 2100, hourly_rate_cents: 1500 }, at);
  must('staff.hire', { org, employee_id: 'E2', name: 'Paul', contract_minutes: 1200, hourly_rate_cents: 1200 }, at);
  const shift = (id, employeeId, date, start, end, breakMinutes) => must('staff.add_shift', {
    org, shift_id: id, employee_id: employeeId, date, start, end, break_minutes: breakMinutes,
  }, at);
  shift('S1', 'E1', '2026-10-30', '09:00', '13:00', 0);
  shift('S2', 'E1', '2026-11-02', '08:00', '16:30', 30);
  for (const day of ['04', '06', '07', '08']) shift(`S-${day}`, 'E1', `2026-11-${day}`, '08:00', '17:30', 30);
  shift('S7', 'E2', '2026-11-03', '08:00', '16:30', 30);
  shift('S8', 'E2', '2026-11-05', '08:00', '16:00', 30);
  shift('S9', 'E2', '2026-11-10', '09:00', '13:00', 0);
}

/**
 * The world of doc §7.1, fully fed.
 */
export function createAcmeWorld(reportsState) {
  const world = createWorld(reportsState);
  feedInventory(world.must);
  feedLedger(world.must);
  feedSupport(world.must);
  feedStaff(world.must);
  return world;
}

/** Decodes the doc notation of a CSV: one string per line, CRLF after each. */
export function csvText(lines) {
  return lines.map((line) => `${line}\r\n`).join('');
}
