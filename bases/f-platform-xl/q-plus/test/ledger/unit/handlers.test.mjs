import { test } from 'node:test';
import assert from 'node:assert/strict';
import { runLedgerOperation, LEDGER_OPERATIONS } from '../../../src/modules/ledger/handlers/handler-table.mjs';
import { LEDGER_OPERATION_ERRORS, isDocumentedLedgerError } from '../../../src/modules/ledger/errors/operation-errors.mjs';
import { conflict } from '../../../src/modules/ledger/errors/ledger-error.mjs';

test('every operation has an error contract', () => {
  assert.deepEqual(Object.keys(LEDGER_OPERATION_ERRORS).sort(), LEDGER_OPERATIONS.map((o) => o.verb).sort());
  assert.equal(isDocumentedLedgerError('status', 'NOT_FOUND'), false);
  assert.equal(isDocumentedLedgerError('nope', 'INVALID_ARGUMENT'), false);
});

test('undocumented codes and foreign errors propagate', () => {
  const runtime = { store: {}, markDirty() { throw new Error('must not mark'); } };
  const undocumented = { verb: 'status', service: () => { throw conflict('x'); }, writes: false };
  assert.throws(() => runLedgerOperation(undocumented, runtime, {}, {}), /must not answer CONFLICT/);
  const crashing = { verb: 'status', service: () => { throw new RangeError('bug'); }, writes: false };
  assert.throws(() => runLedgerOperation(crashing, runtime, {}, {}), RangeError);
});
