import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { newInventory, seedAcme } from '../inventory-harness.mjs';

const ERR = (error) => ({ ok: false, error });

function seeded() {
  const harness = newInventory();
  seedAcme(harness);
  return harness;
}

describe('inventory.schedule_maintenance', () => {
  it('creates a plan with first_due defaulting to today + interval', () => {
    const { call } = seeded();
    const response = call('schedule_maintenance', { org: 'acme', plan_id: 'MP-1', item_id: 'EQ-1', label: ' Révision ', interval_days: 90 }, '2026-01-11T08:00:00Z');
    assert.deepEqual(response.plan, {
      plan_id: 'MP-1', item_id: 'EQ-1', label: 'Révision', interval_days: 90, next_due: '2026-04-11',
      last_done: null, done_count: 0, total_cost_cents: 0, active: true,
    });
  });

  it('reports each documented error', () => {
    const { call } = seeded();
    const plan = { org: 'acme', plan_id: 'MP-1', item_id: 'EQ-1', label: 'Révision', interval_days: 90 };
    assert.deepEqual(call('schedule_maintenance', { ...plan, interval_days: 0 }), ERR('INVALID_ARGUMENT'));
    call('schedule_maintenance', plan);
    assert.deepEqual(call('schedule_maintenance', plan), ERR('ALREADY_EXISTS'));
    assert.deepEqual(call('schedule_maintenance', { ...plan, plan_id: 'MP-2', item_id: 'NOPE' }), ERR('NOT_FOUND'));
    assert.deepEqual(call('schedule_maintenance', { ...plan, plan_id: 'MP-2', label: 'révision' }), ERR('CONFLICT'));
    call('schedule_maintenance', { ...plan, plan_id: 'MP-3', item_id: 'EQ-2' });
    call('dispose_item', { org: 'acme', item_id: 'EQ-2', disposal_date: '2026-01-10' });
    assert.deepEqual(call('schedule_maintenance', { ...plan, plan_id: 'MP-4', item_id: 'EQ-2' }), ERR('FAILED_PRECONDITION'));
  });
});

describe('inventory.start_maintenance / complete_maintenance', () => {
  it('runs the documented planned maintenance example', () => {
    const { call } = seeded();
    call('schedule_maintenance', { org: 'acme', plan_id: 'MP-1', item_id: 'EQ-1', label: 'Révision', interval_days: 90 });
    const started = call('start_maintenance', { org: 'acme', item_id: 'EQ-1', plan_id: 'MP-1' }, '2026-01-12T08:00:00Z');
    assert.deepEqual(started, { ok: true, item_id: 'EQ-1', status: 'in_maintenance', plan_id: 'MP-1', started_at: '2026-01-12T08:00:00Z' });
    assert.deepEqual(call('get_item', { org: 'acme', item_id: 'EQ-1' }).maintenance, { plan_id: 'MP-1', started_at: '2026-01-12T08:00:00Z' });
    assert.deepEqual(call('complete_maintenance', { org: 'acme', item_id: 'EQ-1', cost_cents: 15000, done_date: '2026-01-11' }, '2026-01-13T08:00:00Z'), ERR('OUT_OF_RANGE'));
    assert.deepEqual(call('complete_maintenance', { org: 'acme', item_id: 'EQ-1', cost_cents: 15000, done_date: '2026-01-14' }, '2026-01-13T08:00:00Z'), ERR('OUT_OF_RANGE'));
    const done = call('complete_maintenance', { org: 'acme', item_id: 'EQ-1', cost_cents: 15000 }, '2026-01-13T08:00:00Z');
    assert.deepEqual(done, {
      ok: true, item_id: 'EQ-1', status: 'active', plan_id: 'MP-1', done_date: '2026-01-13',
      cost_cents: 15000, next_due: '2026-04-13', maintenance_cost_cents: 15000,
    });
  });

  it('runs a corrective maintenance without plan', () => {
    const { call } = seeded();
    assert.equal(call('start_maintenance', { org: 'acme', item_id: 'EQ-2' }).plan_id, null);
    const done = call('complete_maintenance', { org: 'acme', item_id: 'EQ-2', cost_cents: 10 });
    assert.equal(done.next_due, null);
    assert.equal(done.maintenance_cost_cents, 10);
  });

  it('reports start errors', () => {
    const { call } = seeded();
    call('schedule_maintenance', { org: 'acme', plan_id: 'MP-1', item_id: 'EQ-1', label: 'R', interval_days: 9 });
    assert.deepEqual(call('start_maintenance', { org: 'acme' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('start_maintenance', { org: 'acme', item_id: 'NOPE' }), ERR('NOT_FOUND'));
    assert.deepEqual(call('start_maintenance', { org: 'acme', item_id: 'EQ-2', plan_id: 'MP-1' }), ERR('NOT_FOUND'));
    call('start_maintenance', { org: 'acme', item_id: 'EQ-1' });
    assert.deepEqual(call('start_maintenance', { org: 'acme', item_id: 'EQ-1' }), ERR('FAILED_PRECONDITION'));
  });

  it('reports complete errors', () => {
    const { call } = seeded();
    assert.deepEqual(call('complete_maintenance', { org: 'acme', item_id: 'EQ-1', cost_cents: -1 }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('complete_maintenance', { org: 'acme', item_id: 'NOPE', cost_cents: 1 }), ERR('NOT_FOUND'));
    assert.deepEqual(call('complete_maintenance', { org: 'acme', item_id: 'EQ-1', cost_cents: 1 }), ERR('FAILED_PRECONDITION'));
  });
});

describe('inventory.list_due_maintenance', () => {
  it('lists overdue and upcoming plans within the horizon (doc example)', () => {
    const { call } = seeded();
    call('schedule_maintenance', { org: 'acme', plan_id: 'MP-1', item_id: 'EQ-1', label: 'Révision', interval_days: 30, first_due: '2026-01-01' });
    call('schedule_maintenance', { org: 'acme', plan_id: 'MP-2', item_id: 'EQ-2', label: 'Nettoyage', interval_days: 30, first_due: '2026-02-10' });
    const response = call('list_due_maintenance', { org: 'acme', horizon_days: 30 }, '2026-01-11T09:00:00Z');
    assert.deepEqual(response, {
      ok: true, as_of: '2026-01-11', until: '2026-02-10',
      plans: [
        { plan_id: 'MP-1', item_id: 'EQ-1', label: 'Révision', next_due: '2026-01-01', days_overdue: 10, state: 'overdue', item_status: 'active' },
        { plan_id: 'MP-2', item_id: 'EQ-2', label: 'Nettoyage', next_due: '2026-02-10', days_overdue: -30, state: 'upcoming', item_status: 'active' },
      ],
    });
    const due = call('list_due_maintenance', { org: 'acme', as_of: '2026-01-01', item_id: 'EQ-1' });
    assert.equal(due.plans[0].state, 'due');
  });

  it('excludes inactive plans and reports errors', () => {
    const { call } = seeded();
    call('schedule_maintenance', { org: 'acme', plan_id: 'MP-2', item_id: 'EQ-2', label: 'N', interval_days: 1, first_due: '2026-01-01' });
    call('dispose_item', { org: 'acme', item_id: 'EQ-2', disposal_date: '2026-01-10' });
    assert.deepEqual(call('list_due_maintenance', { org: 'acme' }).plans, []);
    assert.deepEqual(call('list_due_maintenance', { org: 'acme', horizon_days: 366 }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('list_due_maintenance', { org: 'acme', item_id: 'NOPE' }), ERR('NOT_FOUND'));
  });
});
