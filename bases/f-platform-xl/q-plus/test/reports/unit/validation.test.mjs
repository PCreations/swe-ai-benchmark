import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { captureFailure, ReportsError } from '../../../src/modules/reports/shared/reports-error.mjs';
import { compareCodePoints } from '../../../src/modules/reports/shared/ordering.mjs';
import { normalizeLocation } from '../../../src/modules/reports/validation/scalar-types.mjs';
import { normalizeTitle } from '../../../src/modules/reports/validation/title.mjs';

describe('title normalization (doc §4.4)', () => {
  it('collapses whitespace runs, trims and applies NFC', () => {
    assert.equal(normalizeTitle('  Heures \t\r\n hebdo '), 'Heures hebdo');
    assert.equal(normalizeTitle('Café'), 'Café');
  });

  it('refuses control characters and bad lengths', () => {
    assert.equal(normalizeTitle('a\u007fb'), null);
    assert.equal(normalizeTitle('a\u000bb'), null);
    assert.equal(normalizeTitle('   '), null);
    assert.equal(normalizeTitle('\u{1F600}'.repeat(80)), '\u{1F600}'.repeat(80));
    assert.equal(normalizeTitle('\u{1F600}'.repeat(81)), null);
  });
});

describe('shared helpers', () => {
  it('compares strings by code points', () => {
    assert.equal(compareCodePoints('B', 'a'), -1);
    assert.equal(compareCodePoints('ab', 'a'), 1);
    assert.equal(compareCodePoints('a', 'ab'), -1);
    assert.equal(compareCodePoints('\u{1F600}', '￿'), 1);
    assert.equal(compareCodePoints('x', 'x'), 0);
  });

  it('normalizes locations to ASCII upper case', () => {
    assert.equal(normalizeLocation('dc1-b_x'), 'DC1-B_X');
  });

  it('converts typed failures and rethrows programming errors', () => {
    assert.deepEqual(captureFailure(() => { throw new ReportsError('NOT_FOUND'); }), { ok: false, error: 'NOT_FOUND' });
    assert.throws(() => captureFailure(() => { throw new TypeError('bug'); }), TypeError);
  });
});
