import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { addDays, addMonths, daysBetween, monthsElapsed } from '../../../src/modules/inventory/support/date-arithmetic.mjs';
import { isAcceptedInstant, isAcceptedIsoDate } from '../../../src/modules/inventory/support/calendar.mjs';
import { compareCodePoints, codePointLength, asciiUpperCase } from '../../../src/modules/inventory/support/strings.mjs';
import { nameKeyOf, normalizeFreeText } from '../../../src/modules/inventory/support/text-normalization.mjs';
import { decliningAnnuities, decliningRateBasisPoints } from '../../../src/modules/inventory/domain/depreciation/declining-depreciation.mjs';
import { accumulatedDepreciation } from '../../../src/modules/inventory/domain/depreciation/accumulated-depreciation.mjs';
import { compareMovementNumbers, formatMovementId } from '../../../src/modules/inventory/domain/movement.mjs';
import { computeMovementEffect } from '../../../src/modules/inventory/domain/movement-effects.mjs';
import { dueState } from '../../../src/modules/inventory/domain/maintenance-plan.mjs';
import { paginateAfterCursor } from '../../../src/modules/inventory/application/pagination.mjs';

describe('date arithmetic (doc §2.6)', () => {
  it('computes day differences and additions', () => {
    assert.equal(daysBetween('2026-01-11', '2026-01-01'), 10);
    assert.equal(daysBetween('2024-03-01', '2024-02-28'), 2);
    assert.equal(addDays('2026-01-11', 90), '2026-04-11');
    assert.equal(addDays('2099-12-31', 1), '2100-01-01');
  });

  it('adds months with end-of-month clamping', () => {
    assert.equal(addMonths('2024-01-31', 1), '2024-02-29');
    assert.equal(addMonths('2025-01-31', 1), '2025-02-28');
    assert.equal(addMonths('2025-03-15', 12), '2026-03-15');
    assert.equal(addMonths('2025-11-30', 3), '2026-02-28');
  });

  it('counts elapsed months', () => {
    assert.equal(monthsElapsed('2025-03-15', '2026-06-30'), 15);
    assert.equal(monthsElapsed('2024-01-31', '2026-01-10'), 23);
    assert.equal(monthsElapsed('2024-01-31', '2024-02-29'), 1);
    assert.equal(monthsElapsed('2025-03-15', '2025-03-15'), 0);
    assert.equal(monthsElapsed('2025-03-15', '2024-01-01'), 0);
  });

  it('validates dates and instants', () => {
    assert.equal(isAcceptedIsoDate('2024-02-29'), true);
    assert.equal(isAcceptedIsoDate('2026-02-29'), false);
    assert.equal(isAcceptedIsoDate('2100-01-01'), false);
    assert.equal(isAcceptedIsoDate('2026-00-10'), false);
    assert.equal(isAcceptedIsoDate(20260101), false);
    assert.equal(isAcceptedInstant('2026-01-01T10:00:00Z'), true);
    assert.equal(isAcceptedInstant('2026-01-01 10:00:00Z'), false);
    assert.equal(isAcceptedInstant(null), false);
  });
});

describe('strings and text (doc §2.4, §2.5)', () => {
  it('compares by code points', () => {
    assert.ok(compareCodePoints('Z', 'a') < 0);
    assert.ok(compareCodePoints('\u{1F600}', '￿') > 0);
    assert.ok(compareCodePoints('ab', 'a') > 0);
    assert.equal(compareCodePoints('x', 'x'), 0);
    assert.equal(codePointLength('a\u{1F600}'), 2);
    assert.equal(asciiUpperCase('dc1-é'), 'DC1-é');
  });

  it('normalises free text', () => {
    assert.equal(normalizeFreeText('  Informatique  ', 80), 'Informatique');
    assert.equal(normalizeFreeText('inventaire\tannuel', 80), 'inventaire annuel');
    assert.equal(normalizeFreeText('a  b', 80), 'a  b');
    assert.equal(normalizeFreeText('é', 80), 'é');
    assert.equal(normalizeFreeText('   ', 80), undefined);
    assert.equal(normalizeFreeText('a\u007Fb', 80), undefined);
    assert.equal(normalizeFreeText('abc', 2), undefined);
    assert.equal(nameKeyOf('ÉTÉ'), 'ÉtÉ'); // doc example says "Été", the rule (ASCII only) gives "ÉtÉ"
  });
});

describe('depreciation (doc §4)', () => {
  const terms = (method, life, cost, salvage = 0) => ({ method, useful_life_months: life, cost_cents: cost, salvage_cents: salvage });

  it('computes declining rates and annuities', () => {
    assert.deepEqual([36, 48, 60, 72, 120].map(decliningRateBasisPoints), [4166, 3125, 3500, 2916, 2250]);
    assert.deepEqual(decliningAnnuities(180000, 36), [74988, 52506, 52506]);
    assert.deepEqual(decliningAnnuities(1200000, 60), [420000, 273000, 177450, 164775, 164775]);
  });

  it('computes accumulated depreciation for every method', () => {
    assert.equal(accumulatedDepreciation(terms('declining', 60, 1200000), 15), 488250);
    assert.equal(accumulatedDepreciation(terms('linear', 120, 250000, 10000), 23), 46000);
    assert.equal(accumulatedDepreciation(terms('linear', 120, 250000, 10000), 500), 240000);
    assert.equal(accumulatedDepreciation(terms('none', 120, 250000), 50), 0);
    assert.equal(accumulatedDepreciation(terms('linear', 12, 100, 100), 5), 0);
    assert.equal(accumulatedDepreciation(terms('linear', 12, 100), 0), 0);
  });
});

describe('movements and plans', () => {
  it('formats and compares movement numbers', () => {
    assert.equal(formatMovementId(1), 'MV-000001');
    assert.equal(formatMovementId(1000000), 'MV-1000000');
    assert.ok(compareMovementNumbers('MV-1000000', 'MV-999999') > 0);
    assert.ok(compareMovementNumbers('MV-000002', 'MV-000010') < 0);
    assert.equal(compareMovementNumbers('MV-000000', 'MV-0000000'), 0);
    assert.ok(compareMovementNumbers('MV-000003', 'MV-000002') > 0);
  });

  it('computes movement effects', () => {
    const stock = [{ location: 'A', quantity: 2 }];
    assert.deepEqual(computeMovementEffect(stock, { kind: 'issue', location: 'A', quantity: 2 }), { stock: [], delta: -2 });
    assert.equal(computeMovementEffect(stock, { kind: 'issue', location: 'B', quantity: 1 }), null);
    assert.deepEqual(computeMovementEffect(stock, { kind: 'transfer', location: 'A', to_location: 'B', quantity: 1 }).stock, [
      { location: 'A', quantity: 1 }, { location: 'B', quantity: 1 },
    ]);
  });

  it('classifies due states', () => {
    assert.equal(dueState(1), 'overdue');
    assert.equal(dueState(0), 'due');
    assert.equal(dueState(-1), 'upcoming');
  });

  it('paginates after a cursor', () => {
    const options = { limit: 2, keyOf: (x) => x, isAfter: (key, cursor) => key > cursor };
    assert.deepEqual(paginateAfterCursor(['a', 'b', 'c'], { ...options, cursor: undefined }), { page: ['a', 'b'], nextCursor: 'b' });
    assert.deepEqual(paginateAfterCursor(['a', 'b', 'c'], { ...options, cursor: 'a' }), { page: ['b', 'c'], nextCursor: null });
    assert.deepEqual(paginateAfterCursor(['a'], { ...options, cursor: 'z' }), { page: [], nextCursor: null });
  });
});
