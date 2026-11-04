import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { newSupport, openTicket, send, setupAcme } from '../support-harness.mjs';

const INVALID = { ok: false, error: 'INVALID_ARGUMENT' };
const NOT_FOUND = { ok: false, error: 'NOT_FOUND' };
const FAILED = { ok: false, error: 'FAILED_PRECONDITION' };
const CONFLICT = { ok: false, error: 'CONFLICT' };
const key = (id = 'T-1') => ({ org: 'acme', ticket_id: id });

/** Fresh module with acme configured and one ticket T-1 opened. */
function withTicket(extra = {}) {
  const { module, tracker } = newSupport();
  setupAcme(module);
  openTicket(module, 'T-1', extra);
  return { module, tracker };
}

/** Moves T-1 to `open` with a first response. */
function answered(module) {
  send(module, 'support.assign', { ...key(), assignee: 'a1' }, '2026-11-10T14:35:00Z');
  send(module, 'support.comment', { ...key(), author: 'a1', author_kind: 'agent', body: 'hi' }, '2026-11-10T14:40:00Z');
}

describe('support.open_ticket', () => {
  test('defaults priority to normal and tags to []', () => {
    const { module } = newSupport();
    const view = send(module, 'support.open_ticket', { org: 'o', ticket_id: 'a', title: 't', requester: 'r' });
    assert.equal(view.priority, 'normal');
    assert.deepEqual(view.tags, []);
    assert.deepEqual(module.api.orgs(), ['o']);
  });

  for (const [name, args] of [
    ['missing title', { org: 'o', ticket_id: 'a', requester: 'r' }],
    ['blank title', { org: 'o', ticket_id: 'a', title: ' \t\n ', requester: 'r' }],
    ['title too long', { org: 'o', ticket_id: 'a', title: 'é'.repeat(201), requester: 'r' }],
    ['bad ticket id', { org: 'o', ticket_id: 'a b', title: 't', requester: 'r' }],
    ['ticket id too long', { org: 'o', ticket_id: 'a'.repeat(65), title: 't', requester: 'r' }],
    ['priority null', { org: 'o', ticket_id: 'a', title: 't', requester: 'r', priority: null }],
    ['bad tag', { org: 'o', ticket_id: 'a', title: 't', requester: 'r', tags: ['Bad'] }],
    ['11 tags', { org: 'o', ticket_id: 'a', title: 't', requester: 'r', tags: Array(11).fill('x') }],
    ['tags not array', { org: 'o', ticket_id: 'a', title: 't', requester: 'r', tags: 'x' }],
  ]) {
    test(`INVALID_ARGUMENT: ${name}`, () => {
      const { module } = newSupport();
      assert.deepEqual(send(module, 'support.open_ticket', args), INVALID);
    });
  }

  test('title of exactly 200 code points (astral) is accepted', () => {
    const { module } = newSupport();
    const title = '😀'.repeat(200);
    assert.equal(send(module, 'support.open_ticket', { org: 'o', ticket_id: 'a', title, requester: 'r' }).title, title);
  });

  test('ALREADY_EXISTS whatever the status', () => {
    const { module } = withTicket();
    send(module, 'support.transition', { ...key(), to: 'cancelled' });
    assert.deepEqual(openTicket(module, 'T-1'), { ok: false, error: 'ALREADY_EXISTS' });
  });

  test('RESOURCE_EXHAUSTED at the 6th active ticket of a requester', () => {
    const { module } = newSupport();
    for (const id of ['A', 'B', 'C', 'D', 'E']) {
      assert.equal(openTicket(module, id).ok, true);
    }
    assert.deepEqual(openTicket(module, 'F'), { ok: false, error: 'RESOURCE_EXHAUSTED' });
    assert.equal(openTicket(module, 'F', { requester: 'u9' }).ok, true);
    send(module, 'support.transition', { ...key('A'), to: 'cancelled' });
    assert.equal(openTicket(module, 'G').ok, true);
  });
});

describe('support.get_ticket', () => {
  test('INVALID_ARGUMENT and NOT_FOUND', () => {
    const { module } = withTicket();
    assert.deepEqual(send(module, 'support.get_ticket', { org: 'acme' }), INVALID);
    assert.deepEqual(send(module, 'support.get_ticket', key('nope')), NOT_FOUND);
    assert.deepEqual(send(module, 'support.get_ticket', { org: 'other', ticket_id: 'T-1' }), NOT_FOUND);
  });
});

describe('support.assign', () => {
  test('unassigning keeps the status', () => {
    const { module } = withTicket();
    send(module, 'support.assign', { ...key(), assignee: 'a1' });
    assert.deepEqual(send(module, 'support.assign', { ...key(), assignee: null }, '2026-11-10T15:00:00Z'), {
      ok: true,
      ticket_id: 'T-1',
      assignee: null,
      status: 'open',
    });
    assert.equal(send(module, 'support.get_ticket', key()).updated_at, '2026-11-10T15:00:00Z');
  });

  test('assigning a pending ticket keeps it pending', () => {
    const { module } = withTicket();
    send(module, 'support.transition', { ...key(), to: 'pending' });
    assert.equal(send(module, 'support.assign', { ...key(), assignee: 'a1' }).status, 'pending');
  });

  test('errors in documented order', () => {
    const { module } = withTicket();
    assert.deepEqual(send(module, 'support.assign', key()), INVALID);
    assert.deepEqual(send(module, 'support.assign', { ...key('X'), assignee: 'a' }), NOT_FOUND);
    assert.deepEqual(send(module, 'support.assign', { ...key(), assignee: null }), CONFLICT);
    send(module, 'support.transition', { ...key(), to: 'cancelled' });
    assert.deepEqual(send(module, 'support.assign', { ...key(), assignee: null }), FAILED);
  });
});

describe('support.transition', () => {
  test('errors in documented order', () => {
    const { module } = withTicket();
    assert.deepEqual(send(module, 'support.transition', { ...key(), to: 'done' }), INVALID);
    assert.deepEqual(send(module, 'support.transition', { ...key('X'), to: 'open' }), NOT_FOUND);
    assert.deepEqual(send(module, 'support.transition', { ...key(), to: 'new' }), CONFLICT);
    assert.deepEqual(send(module, 'support.transition', { ...key(), to: 'closed' }), FAILED);
    assert.deepEqual(send(module, 'support.transition', { ...key(), to: 'open' }), FAILED);
    assert.deepEqual(send(module, 'support.transition', { ...key(), to: 'resolved' }), FAILED);
  });

  test('closed and cancelled are final', () => {
    const { module } = withTicket();
    send(module, 'support.transition', { ...key(), to: 'cancelled' }, '2026-11-10T15:00:00Z');
    assert.deepEqual(send(module, 'support.transition', { ...key(), to: 'open' }), FAILED);
    const view = send(module, 'support.get_ticket', key(), '2026-11-20T15:00:00Z');
    assert.equal(view.cancelled_at, '2026-11-10T15:00:00Z');
    assert.equal(view.sla.first_response.state, 'cancelled');
    assert.equal(view.sla.resolution.state, 'cancelled');
    assert.equal(view.sla.resolution.elapsed_minutes, 30);
  });

  test('resolved -> open reopens and counts', () => {
    const { module } = withTicket();
    answered(module);
    send(module, 'support.transition', { ...key(), to: 'resolved' }, '2026-11-10T15:00:00Z');
    const reopened = send(module, 'support.transition', { ...key(), to: 'open' }, '2026-11-10T15:10:00Z');
    assert.equal(reopened.from, 'resolved');
    const view = send(module, 'support.get_ticket', key(), '2026-11-10T15:10:00Z');
    assert.equal(view.reopen_count, 1);
    assert.equal(view.resolved_at, null);
    assert.equal(view.sla.resolution.elapsed_minutes, 30);
  });
});

describe('support.set_priority', () => {
  test('recomputes both SLA from creation', () => {
    const { module } = withTicket({ priority: 'high' });
    const response = send(module, 'support.set_priority', { ...key(), priority: 'low' }, '2026-11-10T15:00:00Z');
    assert.equal(response.priority, 'low');
    assert.equal(response.sla.first_response.target_minutes, 1440);
    assert.equal(response.sla.resolution.elapsed_minutes, 30);
  });

  test('errors in documented order', () => {
    const { module } = withTicket();
    assert.deepEqual(send(module, 'support.set_priority', { ...key(), priority: 'max' }), INVALID);
    assert.deepEqual(send(module, 'support.set_priority', { ...key('X'), priority: 'low' }), NOT_FOUND);
    assert.deepEqual(send(module, 'support.set_priority', { ...key(), priority: 'normal' }), CONFLICT);
    answered(module);
    send(module, 'support.transition', { ...key(), to: 'resolved' });
    assert.deepEqual(send(module, 'support.set_priority', { ...key(), priority: 'normal' }), FAILED);
  });
});
