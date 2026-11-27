import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { parseRelativeValue, resolveTemporalValue } from '../../../src/modules/reports/time/relative-values.mjs';
import { DATE_TYPE, MONTH_TYPE, WEEK_TYPE, isAbsoluteInstant } from '../../../src/modules/reports/validation/temporal-types.mjs';

const AT = '2026-11-15T12:00:00Z';
const resolve = (value, kind, at = AT) => resolveTemporalValue(value, kind, at);

describe('relative temporal values (doc §2.4)', () => {
  it('resolves the documented examples', () => {
    assert.equal(resolve('@today-30', 'date').value, '2026-10-16');
    assert.equal(resolve('@eom-1', 'date').value, '2026-10-31');
    assert.equal(resolve('@eom', 'date').value, '2026-11-30');
    assert.equal(resolve('@month-11', 'month').value, '2025-12');
    assert.equal(resolve('@week', 'week').value, '2026-W46');
    assert.equal(resolve('@week-2', 'week').value, '2026-W44');
    assert.equal(resolve('@today', 'date').value, '2026-11-15');
  });

  it('leaves absolute values unchanged', () => {
    assert.deepEqual(resolve('2026-01', 'month'), { value: '2026-01', inRange: true });
  });

  it('flags values resolved outside 2000–2099, using the ISO year for weeks', () => {
    assert.equal(resolve('@month-1', 'month', '2000-01-10T00:00:00Z').inRange, false);
    assert.equal(resolve('@eom-1', 'date', '2000-01-10T00:00:00Z').inRange, false);
    assert.equal(resolve('@week', 'week', '2000-01-02T00:00:00Z').inRange, false);
    assert.equal(resolve('@today-1', 'date', '2000-01-02T00:00:00Z').inRange, true);
  });

  it('parses only well-formed values of the right kind', () => {
    assert.deepEqual(parseRelativeValue('@week-520', 'week'), { anchor: 'week', offset: 520 });
    for (const [value, kind] of [
      ['@week-521', 'week'], ['@month-01', 'month'], ['@month-0', 'month'], ['@today-3661', 'date'],
      ['@eom-121', 'date'], ['@today', 'month'], ['@now', 'date'], ['@month-12345', 'month'],
    ]) assert.equal(parseRelativeValue(value, kind), null, value);
  });

  it('accepts absolute or relative forms per type', () => {
    assert.equal(DATE_TYPE.accepts('@eom-120'), true);
    assert.equal(DATE_TYPE.accepts('1999-12-31'), false);
    assert.equal(DATE_TYPE.accepts(20261115), false);
    assert.equal(MONTH_TYPE.accepts('2100-01'), false);
    assert.equal(MONTH_TYPE.accepts('2026-00'), false);
    assert.equal(WEEK_TYPE.accepts('2026-W5'), false);
    assert.equal(WEEK_TYPE.accepts('1999-W10'), false);
  });

  it('validates instants', () => {
    assert.equal(isAbsoluteInstant('2026-11-15T23:59:59Z'), true);
    for (const value of ['2026-11-15T23:60:00Z', '2026-02-29T00:00:00Z', '1999-01-01T00:00:00Z', '2026-11-15 12:00:00Z', 5]) {
      assert.equal(isAbsoluteInstant(value), false, String(value));
    }
  });
});
