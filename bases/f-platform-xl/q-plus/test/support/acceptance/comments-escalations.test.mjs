import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { newSupport, openTicket, send, setupAcme } from '../support-harness.mjs';

const INVALID = { ok: false, error: 'INVALID_ARGUMENT' };
const NOT_FOUND = { ok: false, error: 'NOT_FOUND' };
const FAILED = { ok: false, error: 'FAILED_PRECONDITION' };
const EXHAUSTED = { ok: false, error: 'RESOURCE_EXHAUSTED' };
const key = (id = 'T-1') => ({ org: 'acme', ticket_id: id });
const agentSays = (body, extra = {}) => ({ ...key(), author: 'a1', author_kind: 'agent', body, ...extra });
const requesterSays = (body) => ({ ...key(), author: 'u1', author_kind: 'requester', body });

function withTicket(extra = {}) {
  const { module } = newSupport();
  setupAcme(module);
  openTicket(module, 'T-1', extra);
  return module;
}

describe('support.comment', () => {
  test('body normalisation keeps inner blanks and tabs', () => {
    const module = withTicket();
    send(module, 'support.comment', agentSays('\n\t  a\r\rb \t c\r\n\n  '));
    const { comments } = send(module, 'support.list_comments', key());
    assert.equal(comments[0].body, 'a\n\nb \t c');
  });

  test('a requester comment on a new ticket changes nothing but adds it', () => {
    const module = withTicket();
    const response = send(module, 'support.comment', requesterSays('hello'));
    assert.deepEqual(response, { ok: true, ticket_id: 'T-1', seq: 1, status: 'new', first_response_at: null });
  });

  test('a requester comment on a pending ticket reopens it without assignee', () => {
    const module = withTicket();
    send(module, 'support.transition', { ...key(), to: 'pending' });
    assert.equal(send(module, 'support.comment', requesterSays('back')).status, 'open');
  });

  for (const [name, args] of [
    ['requester + internal', { ...requesterSays('x'), visibility: 'internal' }],
    ['empty body', agentSays(' \n\t ')],
    ['body too long', agentSays('x'.repeat(5001))],
    ['vertical tab', agentSays('a\u000Bb')],
    ['bad author kind', { ...agentSays('x'), author_kind: 'bot' }],
    ['bad visibility', agentSays('x', { visibility: 'private' })],
    ['missing author', { ...key(), author_kind: 'agent', body: 'x' }],
  ]) {
    test(`INVALID_ARGUMENT: ${name}`, () => {
      assert.deepEqual(send(withTicket(), 'support.comment', args), INVALID);
    });
  }

  test('NOT_FOUND, FAILED_PRECONDITION', () => {
    const module = withTicket();
    assert.deepEqual(send(module, 'support.comment', { ...agentSays('x'), ticket_id: 'X' }), NOT_FOUND);
    send(module, 'support.transition', { ...key(), to: 'cancelled' });
    assert.deepEqual(send(module, 'support.comment', agentSays('x')), FAILED);
  });

  test('RESOURCE_EXHAUSTED at the 201st comment', () => {
    const module = withTicket();
    for (let index = 1; index <= 200; index += 1) {
      assert.equal(send(module, 'support.comment', agentSays(`c${index}`, { visibility: 'internal' })).seq, index);
    }
    assert.deepEqual(send(module, 'support.comment', agentSays('one more')), EXHAUSTED);
    assert.equal(send(module, 'support.get_ticket', key()).first_response_at, null);
  });
});

describe('support.list_comments', () => {
  test('filters on visibility, all by default', () => {
    const module = withTicket();
    send(module, 'support.comment', agentSays('internal', { visibility: 'internal' }));
    send(module, 'support.comment', agentSays('public'));
    assert.equal(send(module, 'support.list_comments', key()).comments.length, 2);
    const internal = send(module, 'support.list_comments', { ...key(), visibility: 'internal' }).comments;
    assert.deepEqual(internal.map((comment) => comment.seq), [1]);
  });

  test('INVALID_ARGUMENT and NOT_FOUND', () => {
    const module = withTicket();
    assert.deepEqual(send(module, 'support.list_comments', { ...key(), visibility: null }), INVALID);
    assert.deepEqual(send(module, 'support.list_comments', key('X')), NOT_FOUND);
  });
});

describe('support.escalate', () => {
  test('raises level and priority up to 3, then RESOURCE_EXHAUSTED', () => {
    const module = withTicket({ priority: 'low' });
    const priorities = [1, 2, 3].map((level) => {
      const response = send(module, 'support.escalate', { ...key(), reason: `r${level}` });
      assert.equal(response.escalation_level, level);
      return response.priority;
    });
    assert.deepEqual(priorities, ['normal', 'high', 'urgent']);
    assert.deepEqual(send(module, 'support.escalate', { ...key(), reason: 'again' }), EXHAUSTED);
    const view = send(module, 'support.get_ticket', key());
    assert.deepEqual(view.escalations[0], { level: 1, kind: 'manual', reason: 'r1', at: '2026-11-02T08:00:00Z' });
  });

  test('INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION', () => {
    const module = withTicket();
    assert.deepEqual(send(module, 'support.escalate', { ...key(), reason: '' }), INVALID);
    assert.deepEqual(send(module, 'support.escalate', { ...key('X'), reason: 'r' }), NOT_FOUND);
    send(module, 'support.transition', { ...key(), to: 'cancelled' });
    assert.deepEqual(send(module, 'support.escalate', { ...key(), reason: 'r' }), FAILED);
  });
});

describe('support.run_escalations', () => {
  test('skips level 3 tickets and leaves their marker false', () => {
    const module = withTicket({ priority: 'urgent' });
    for (const reason of ['a', 'b', 'c']) {
      send(module, 'support.escalate', { ...key(), reason });
    }
    const late = '2026-12-01T12:00:00Z';
    assert.deepEqual(send(module, 'support.run_escalations', { org: 'acme' }, late), { ok: true, escalated: [] });
  });

  test('an auto escalation is recorded with reason sla_breach', () => {
    const module = withTicket({ priority: 'urgent' });
    const late = '2026-12-01T12:00:00Z';
    send(module, 'support.run_escalations', { org: 'acme' }, late);
    const view = send(module, 'support.get_ticket', key(), late);
    assert.deepEqual(view.escalations, [{ level: 1, kind: 'auto', reason: 'sla_breach', at: late }]);
    assert.equal(view.updated_at, late);
  });

  test('unknown org: nothing escalated, org not recorded', () => {
    const { module, tracker } = newSupport();
    assert.deepEqual(send(module, 'support.run_escalations', { org: 'ghost' }), { ok: true, escalated: [] });
    assert.deepEqual(module.api.orgs(), []);
    assert.equal(tracker.dirty, 0);
  });

  test('INVALID_ARGUMENT', () => {
    const { module } = newSupport();
    assert.deepEqual(send(module, 'support.run_escalations', { org: 'o', dry: true }), INVALID);
  });
});
