import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { createTicketRecord } from '../../../src/modules/support/tickets/ticket-record.mjs';
import { applyStatusChange, assertExplicitTransition, isListedTransition } from '../../../src/modules/support/tickets/status-machine.mjs';
import { appendComment } from '../../../src/modules/support/tickets/comment-log.mjs';
import { applyEscalation } from '../../../src/modules/support/tickets/escalation-ledger.mjs';
import { raisedPriority } from '../../../src/modules/support/tickets/ticket-vocabulary.mjs';
import { firstResponseState } from '../../../src/modules/support/sla/first-response-sla.mjs';
import { resolutionBasis, resolutionState } from '../../../src/modules/support/sla/resolution-sla.mjs';
import { SlaEvaluator } from '../../../src/modules/support/sla/sla-evaluator.mjs';
import { createEmptyOrgState } from '../../../src/modules/support/state/org-state.mjs';
import { SupportStore } from '../../../src/modules/support/state/support-store.mjs';
import { SupportError, isSupportError } from '../../../src/modules/support/shared/errors.mjs';
import { policyForPriority } from '../../../src/modules/support/sla/sla-policies.mjs';
import { isDocumentedSupportError } from '../../../src/modules/support/application/operation-catalog.mjs';

const fresh = (now = 1000) =>
  createTicketRecord({ ticket_id: 't', title: 'x', requester: 'r', priority: 'normal', tags: [] }, now);

describe('status machine', () => {
  test('pauses open and close with pausing statuses', () => {
    const ticket = fresh();
    applyStatusChange(ticket, 'pending', 2000);
    applyStatusChange(ticket, 'resolved', 3000);
    assert.deepEqual(ticket.pauses, [[2000, 3000], [3000, null]]);
    applyStatusChange(ticket, 'closed', 4000);
    assert.deepEqual(ticket.pauses[1], [3000, 4000]);
    assert.equal(ticket.closed_at, 4000);
    assert.equal(ticket.resolved_at, 3000);
  });

  test('transition table', () => {
    assert.equal(isListedTransition('resolved', 'closed'), true);
    assert.equal(isListedTransition('pending', 'new'), false);
    const ticket = fresh();
    ticket.assignee = 'a';
    assert.doesNotThrow(() => assertExplicitTransition(ticket, 'open'));
  });
});

describe('comments and escalations', () => {
  test('an internal agent comment is never a first response', () => {
    const ticket = fresh();
    appendComment(ticket, { author: 'a', author_kind: 'agent', visibility: 'internal', body: 'x' }, 1500);
    assert.equal(ticket.first_response_at, null);
    appendComment(ticket, { author: 'r', author_kind: 'requester', visibility: 'public', body: 'x' }, 1600);
    assert.equal(ticket.first_response_at, null);
  });

  test('priority bump saturates at urgent', () => {
    assert.equal(raisedPriority('high'), 'urgent');
    assert.equal(raisedPriority('urgent'), 'urgent');
    const ticket = fresh();
    applyEscalation(ticket, 'manual', 'why', 2000);
    assert.equal(ticket.auto_escalated, false);
    assert.equal(ticket.priority, 'high');
  });
});

describe('SLA states', () => {
  test('first response', () => {
    const ticket = fresh();
    assert.equal(firstResponseState(ticket, 5000, 4000), 'running');
    assert.equal(firstResponseState(ticket, 5000, 5001), 'breached');
    ticket.first_response_at = 5000;
    assert.equal(firstResponseState(ticket, 5000, 9999), 'met');
    ticket.first_response_at = 5001;
    assert.equal(firstResponseState(ticket, 5000, 0), 'breached');
    ticket.first_response_at = null;
    ticket.status = 'cancelled';
    ticket.cancelled_at = 6000;
    assert.equal(firstResponseState(ticket, 5000, 0), 'breached');
  });

  test('resolution states per status', () => {
    assert.equal(resolutionState('closed', 10, 10), 'met');
    assert.equal(resolutionState('resolved', 11, 10), 'breached');
    assert.equal(resolutionState('cancelled', 11, 10), 'breached');
    assert.equal(resolutionState('pending', 10, 10), 'paused');
    assert.equal(resolutionState('new', 11, 10), 'breached');
  });

  test('resolution basis excludes the pause opened by the resolution itself', () => {
    const ticket = fresh();
    applyStatusChange(ticket, 'pending', 2000);
    applyStatusChange(ticket, 'resolved', 3000);
    assert.deepEqual(resolutionBasis(ticket, 9000), { reference: 3000, pauses: [[2000, 3000]] });
    ticket.status = 'open';
    assert.deepEqual(resolutionBasis(ticket, 9000).pauses, [[2000, 3000], [3000, 9000]]);
  });

  test('a pending ticket past its target is breached and has no due', () => {
    const orgState = createEmptyOrgState();
    const ticket = fresh(0);
    applyStatusChange(ticket, 'pending', 400 * 86400);
    const sla = new SlaEvaluator(orgState).evaluate(ticket, 500 * 86400);
    assert.equal(sla.resolution.state, 'breached');
    assert.equal(sla.resolution.due, null);
    assert.equal(sla.breached, true);
  });
});

describe('store and errors', () => {
  test('restores from a snapshot and ignores garbage', () => {
    assert.deepEqual(new SupportStore(null).orgIds(), []);
    assert.deepEqual(new SupportStore({ version: 1 }).orgIds(), []);
    const store = new SupportStore(undefined);
    store.commit('x', createEmptyOrgState());
    assert.deepEqual(new SupportStore(store.snapshot()).orgIds(), ['x']);
  });

  test('typed errors', () => {
    const error = new SupportError('NOT_FOUND', 'detail');
    assert.equal(isSupportError(error), true);
    assert.equal(isSupportError(new Error('x')), false);
    assert.match(error.message, /NOT_FOUND: detail/);
    assert.equal(new SupportError('CONFLICT').message, 'CONFLICT');
  });

  test('policy lookup falls back to defaults', () => {
    assert.deepEqual(policyForPriority({}, 'urgent'), { first_response_minutes: 60, resolution_minutes: 240 });
  });
});

describe('documented error catalog', () => {
  test('codes are checked per operation', () => {
    assert.equal(isDocumentedSupportError('support.metrics', 'OUT_OF_RANGE'), true);
    assert.equal(isDocumentedSupportError('support.get_calendar', 'NOT_FOUND'), false);
    assert.equal(isDocumentedSupportError('support.nope', 'INVALID_ARGUMENT'), false);
  });
});
