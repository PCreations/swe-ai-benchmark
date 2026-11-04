import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { newSupport, openTicket, reload, send, setupAcme } from '../support-harness.mjs';

const INVALID = { ok: false, error: 'INVALID_ARGUMENT' };

function withTickets(ids) {
  const { module } = newSupport();
  setupAcme(module);
  ids.forEach((id, index) => openTicket(module, id, { requester: `u${index}` }));
  return module;
}

describe('support.list_tickets', () => {
  test('cursor need not exist; next_cursor null on the last page', () => {
    const module = withTickets(['a', 'b', 'c', 'B']);
    const page = send(module, 'support.list_tickets', { org: 'acme', cursor: 'Z', limit: 2 });
    assert.deepEqual(page.tickets.map((row) => row.ticket_id), ['a', 'b']);
    assert.equal(page.next_cursor, 'b');
    const last = send(module, 'support.list_tickets', { org: 'acme', cursor: 'b' });
    assert.deepEqual(last.tickets.map((row) => row.ticket_id), ['c']);
    assert.equal(last.next_cursor, null);
  });

  test('equality filters and breached=false', () => {
    const module = withTickets(['a', 'b']);
    send(module, 'support.assign', { org: 'acme', ticket_id: 'b', assignee: 'x' });
    const byAssignee = send(module, 'support.list_tickets', { org: 'acme', assignee: 'x' });
    assert.deepEqual(byAssignee.tickets.map((row) => row.ticket_id), ['b']);
    const byStatus = send(module, 'support.list_tickets', { org: 'acme', status: 'new', priority: 'normal' });
    assert.deepEqual(byStatus.tickets.map((row) => row.ticket_id), ['a']);
    const fine = send(module, 'support.list_tickets', { org: 'acme', breached: false });
    assert.equal(fine.tickets.length, 2);
  });

  test('a pending ticket has a null resolution_due', () => {
    const module = withTickets(['a']);
    send(module, 'support.transition', { org: 'acme', ticket_id: 'a', to: 'pending' });
    assert.equal(send(module, 'support.list_tickets', { org: 'acme' }).tickets[0].resolution_due, null);
  });

  for (const [name, args] of [
    ['limit 0', { org: 'acme', limit: 0 }],
    ['limit 101', { org: 'acme', limit: 101 }],
    ['breached string', { org: 'acme', breached: 'yes' }],
    ['cursor null', { org: 'acme', cursor: null }],
    ['assignee null', { org: 'acme', assignee: null }],
    ['bad status', { org: 'acme', status: 'old' }],
  ]) {
    test(`INVALID_ARGUMENT: ${name}`, () => {
      assert.deepEqual(send(withTickets([]), 'support.list_tickets', args), INVALID);
    });
  }
});

describe('support.metrics', () => {
  test('empty period gives zeroes and nulls', () => {
    const { module } = newSupport();
    const response = send(module, 'support.metrics', { org: 'none', from: '2026-01-01', to: '2026-12-31' });
    assert.equal(response.created, 0);
    assert.equal(response.first_response.compliance_bp, null);
    assert.equal(response.resolution.compliance_bp, null);
    assert.equal(response.avg_first_response_minutes, null);
    assert.deepEqual(response.by_priority, { low: 0, normal: 0, high: 0, urgent: 0 });
  });

  test('population uses the local creation date', () => {
    const module = withTickets([]);
    openTicket(module, 'late', {}, '2026-11-30T23:30:00Z');
    const nov = send(module, 'support.metrics', { org: 'acme', from: '2026-11-01', to: '2026-11-30' });
    const dec = send(module, 'support.metrics', { org: 'acme', from: '2026-12-01', to: '2026-12-01' });
    assert.equal(nov.created, 0);
    assert.equal(dec.created, 1);
  });

  test('366 days accepted, from > to rejected', () => {
    const { module } = newSupport();
    assert.equal(send(module, 'support.metrics', { org: 'o', from: '2024-01-01', to: '2024-12-31' }).ok, true);
    assert.deepEqual(send(module, 'support.metrics', { org: 'o', from: '2024-01-02', to: '2024-01-01' }), INVALID);
    assert.deepEqual(send(module, 'support.metrics', { org: 'o', from: '2024-01-01' }), INVALID);
    assert.deepEqual(send(module, 'support.metrics', { org: 'o', from: '2023-01-01', to: '2024-01-02' }), {
      ok: false,
      error: 'OUT_OF_RANGE',
    });
  });
});

describe('api and persistence', () => {
  test('api.tickets matches get_ticket at the given instant', () => {
    const module = withTickets(['T-9', 'T-1']);
    const at = '2026-11-20T10:00:00Z';
    const rows = module.api.tickets('acme', at);
    assert.deepEqual(rows.map((row) => row.ticket_id), ['T-1', 'T-9']);
    const view = send(module, 'support.get_ticket', { org: 'acme', ticket_id: 'T-1' }, at);
    assert.deepEqual(rows[0], {
      ticket_id: 'T-1',
      requester: view.requester,
      status: view.status,
      priority: view.priority,
      assignee: view.assignee,
      escalation_level: view.escalation_level,
      created_at: view.created_at,
      first_response_at: view.first_response_at,
      resolved_at: view.resolved_at,
      first_response: { due: view.sla.first_response.due, state: view.sla.first_response.state },
      resolution: {
        due: view.sla.resolution.due,
        state: view.sla.resolution.state,
        elapsed_minutes: view.sla.resolution.elapsed_minutes,
      },
      sla_met: false,
    });
    assert.equal(module.api.tickets('acme', '2026-11-10T15:00:00Z')[0].sla_met, true);
  });

  test('api.orgs is sorted by code points; unknown org gives []', () => {
    const { module } = newSupport();
    for (const org of ['b', 'B', 'a']) {
      send(module, 'support.add_holiday', { org, date: '2026-01-01' });
    }
    assert.deepEqual(module.api.orgs(), ['B', 'a', 'b']);
    assert.deepEqual(module.api.tickets('zzz', '2026-01-01T00:00:00Z'), []);
    assert.throws(() => module.api.tickets('a', 'yesterday'), TypeError);
  });

  test('a reloaded module answers identically', () => {
    const module = withTickets(['a', 'b']);
    send(module, 'support.transition', { org: 'acme', ticket_id: 'a', to: 'pending' }, '2026-11-10T15:00:00Z');
    const copy = reload(module);
    const at = '2026-11-25T10:00:00Z';
    assert.deepEqual(copy.api.tickets('acme', at), module.api.tickets('acme', at));
    assert.deepEqual(copy.snapshot(), module.snapshot());
    assert.deepEqual(
      send(copy, 'support.get_calendar', { org: 'acme' }),
      send(module, 'support.get_calendar', { org: 'acme' }),
    );
  });

  test('every documented operation has a handler', () => {
    const { module } = newSupport();
    assert.equal(module.id, 'support');
    assert.equal(Object.keys(module.handlers).length, 16);
  });

  test('an invalid request clock is an INVALID_ARGUMENT', () => {
    const { module } = newSupport();
    const response = module.handlers['support.get_calendar']({ org: 'o' }, { at: '2026-13-01T00:00:00Z' });
    assert.deepEqual(response, INVALID);
  });
});
