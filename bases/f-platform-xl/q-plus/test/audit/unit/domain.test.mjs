import { test } from 'node:test';
import assert from 'node:assert/strict';
import { actionHasPrefix } from '../../../src/modules/audit/query/event-filter.mjs';
import { compareGroups, topGroups } from '../../../src/modules/audit/query/grouping.mjs';
import { pageOfEvents, isBeyondCursor } from '../../../src/modules/audit/query/seq-pagination.mjs';
import { holdCoversEvent, isEventFrozen } from '../../../src/modules/audit/domain/legal-hold.mjs';
import { isAtLeastSeverity, severityRank } from '../../../src/modules/audit/domain/severity.mjs';
import { quoteAuditCsvField } from '../../../src/modules/audit/format/csv-events.mjs';
import { AuditError, isAuditError, auditConflict } from '../../../src/modules/audit/errors/audit-error.mjs';
import { isDocumentedAuditError, assertDocumentedAuditError, AUDIT_OPERATION_ERRORS } from '../../../src/modules/audit/errors/operation-errors.mjs';
import { runAuditOperation } from '../../../src/modules/audit/handlers/operation-runner.mjs';
import { genesisLink, nextPositionAfter } from '../../../src/modules/audit/chain/chain-link.mjs';
import { hasIdempotencyKey, toEventInput } from '../../../src/modules/audit/domain/event-input.mjs';
import { normalizeDataPayload } from '../../../src/modules/audit/validation/data-payload.mjs';
import { trimReasonEdges } from '../../../src/modules/audit/validation/reason-text.mjs';
import { isRetentionEnabled } from '../../../src/modules/audit/domain/retention-policy.mjs';
import { AUDIT_OPERATIONS } from '../../../src/modules/audit/handlers/audit-handlers.mjs';

test('action prefixes are segment-wise', () => {
  assert.equal(actionHasPrefix('user.login', 'user'), true);
  assert.equal(actionHasPrefix('user', 'user'), true);
  assert.equal(actionHasPrefix('username.change', 'user'), false);
});

test('groups sort by count desc then key', () => {
  assert.ok(compareGroups({ key: 'b', count: 2 }, { key: 'a', count: 1 }) < 0);
  assert.ok(compareGroups({ key: 'b', count: 1 }, { key: 'a', count: 1 }) > 0);
  const events = [{ actor: 'x' }, { actor: 'y' }, { actor: 'y' }];
  assert.deepEqual(topGroups(events, 'actor', 5), { groups: [{ key: 'y', count: 2 }, { key: 'x', count: 1 }], other: 0 });
});

test('seq pagination', () => {
  const events = [{ seq: 3 }, { seq: 2 }, { seq: 1 }];
  assert.equal(isBeyondCursor(2, { order: 'desc', seq: 3 }), true);
  assert.deepEqual(pageOfEvents(events, { order: 'desc', limit: 3 }), { events, nextCursor: null });
  assert.deepEqual(pageOfEvents(events, { order: 'desc', limit: 1, cursor: { order: 'desc', seq: 3 } }).nextCursor, 'desc:2');
});

test('holds, severities, csv quoting, chain links, retention', () => {
  const event = { target_type: 'invoice', target_id: 'F-1' };
  assert.equal(holdCoversEvent({ target_type: 'invoice', target_id: null }, event), true);
  assert.equal(holdCoversEvent({ target_type: 'invoice', target_id: 'F-2' }, event), false);
  assert.equal(isEventFrozen([], event), false);
  assert.equal(severityRank('critical'), 3);
  assert.equal(isAtLeastSeverity('info', 'notice'), false);
  assert.equal(quoteAuditCsvField('a\nb'), '"a\nb"');
  assert.equal(quoteAuditCsvField('a\rb'), '"a\rb"');
  assert.equal(quoteAuditCsvField('ab'), 'ab');
  assert.deepEqual(nextPositionAfter(genesisLink()), { seq: 1, prevHash: '0'.repeat(64) });
  assert.equal(isRetentionEnabled(null), false);
});

test('inputs, payloads and reasons', () => {
  assert.deepEqual(toEventInput({ org: 'o', actor: 'a', action: 'x', target_type: 't', target_id: '1', severity: 'info' }),
    { actor: 'a', action: 'x', severity: 'info', target_type: 't', target_id: '1' });
  assert.equal(hasIdempotencyKey({}), false);
  assert.deepEqual(Object.keys(normalizeDataPayload({ b: 1, a: 2, constructor: 3 }, true)), ['a', 'b', 'constructor']);
  assert.equal(trimReasonEdges('\r\n x \t'), 'x');
});

test('error contracts cover every operation', () => {
  assert.deepEqual(Object.keys(AUDIT_OPERATION_ERRORS).sort(), AUDIT_OPERATIONS.map((o) => o.verb).sort());
  assert.equal(isDocumentedAuditError('verify_chain', 'OUT_OF_RANGE'), false);
  assert.equal(isDocumentedAuditError('unknown', 'INVALID_ARGUMENT'), false);
  assert.throws(() => assertDocumentedAuditError('stats', 'NOT_FOUND'), /must not answer/);
  assert.throws(() => new AuditError('BOOM'), TypeError);
  assert.equal(isAuditError(auditConflict('x')), true);
  assert.equal(new AuditError('NOT_FOUND').message, 'NOT_FOUND');
});

test('operation runner: undocumented codes and foreign errors propagate', () => {
  const runtime = { store: {}, markDirty() { throw new Error('must not mark'); } };
  const undocumented = { verb: 'stats', service: () => { throw auditConflict('x'); }, writes: true };
  assert.throws(() => runAuditOperation(undocumented, runtime, {}, {}), /must not answer/);
  const crashing = { verb: 'stats', service: () => { throw new RangeError('bug'); }, writes: false };
  assert.throws(() => runAuditOperation(crashing, runtime, {}, {}), RangeError);
});
