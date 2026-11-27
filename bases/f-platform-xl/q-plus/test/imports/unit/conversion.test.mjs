import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { convertMoneyCell } from '../../../src/modules/imports/conversion/money-cells.mjs';
import { convertDateCell } from '../../../src/modules/imports/conversion/date-cells.mjs';
import { convertEnumCell, convertIntegerCell } from '../../../src/modules/imports/conversion/scalar-cells.mjs';
import { headerKeyOf, trimSpacesAndTabs } from '../../../src/modules/imports/support/cell-trimming.mjs';
import { orderByCodePoints, exceedsCodePoints } from '../../../src/modules/imports/support/code-point-strings.mjs';

const money = (cell, separator = '.') => convertMoneyCell(cell, separator);

describe('money cells (doc §4)', () => {
  it('accepts the documented amounts with a point', () => {
    assert.deepEqual(money('12,000.00'), { ok: true, value: 1200000 });
    assert.deepEqual(money('2 500.5'), { ok: true, value: 250050 });
    assert.deepEqual(money('49.90'), { ok: true, value: 4990 });
    assert.deepEqual(money('1800'), { ok: true, value: 180000 });
    assert.deepEqual(money('1 234 567'), { ok: true, value: 123456700 });
    assert.deepEqual(money('999999999999.99'), { ok: true, value: 99999999999999 });
  });

  it('refuses the documented invalid amounts', () => {
    for (const cell of ['99.999', '1,23', '1 000,000', '-5', '1,000 000', '1234,567', '€5', '1.', '.5', '1234567890123', '1,000,000,000,000']) {
      assert.deepEqual(money(cell), { ok: false, code: 'invalid_money' }, cell);
    }
  });

  it('accepts amounts with a comma decimal separator', () => {
    assert.deepEqual(money('1.234,5', ','), { ok: true, value: 123450 });
    assert.deepEqual(money('12,50', ','), { ok: true, value: 1250 });
    assert.deepEqual(money('12.50', ','), { ok: false, code: 'invalid_money' });
  });
});

describe('date, integer and enum cells (doc §4)', () => {
  it('converts iso and dmy dates', () => {
    assert.deepEqual(convertDateCell('2026-01-31', 'iso'), { ok: true, value: '2026-01-31' });
    assert.deepEqual(convertDateCell('1/2/2024', 'dmy'), { ok: true, value: '2024-02-01' });
    assert.deepEqual(convertDateCell('29/02/2024', 'dmy'), { ok: true, value: '2024-02-29' });
    for (const [cell, format] of [['32/01/2026', 'dmy'], ['2026-1-31', 'iso'], ['29/02/2026', 'dmy'], ['2100-01-01', 'iso'], ['31/04/2026', 'dmy'], ['1/13/2026', 'dmy'], ['2026-01-31', 'dmy']]) {
      assert.deepEqual(convertDateCell(cell, format), { ok: false, code: 'invalid_date' }, cell);
    }
  });

  it('converts integers of 1 to 9 digits', () => {
    assert.deepEqual(convertIntegerCell('007'), { ok: true, value: 7 });
    assert.deepEqual(convertIntegerCell('999999999'), { ok: true, value: 999999999 });
    for (const cell of ['1000000000', '+1', '1 0', '1.0', 'abc', '٣']) {
      assert.deepEqual(convertIntegerCell(cell), { ok: false, code: 'invalid_integer' }, cell);
    }
  });

  it('converts enumerations case-insensitively for ASCII only', () => {
    assert.deepEqual(convertEnumCell('TRANSFER', ['transfer']), { ok: true, value: 'transfer' });
    assert.deepEqual(convertEnumCell('Declining', ['declining']), { ok: true, value: 'declining' });
    assert.deepEqual(convertEnumCell('other', ['transfer']), { ok: false, code: 'invalid_enum' });
  });
});

describe('string support', () => {
  it('trims only spaces and tabs, and builds header keys', () => {
    assert.equal(trimSpacesAndTabs(' \t a  \t'), 'a ');
    assert.equal(headerKeyOf('  Libellé '), headerKeyOf('libellé'));
    assert.equal(headerKeyOf('LIBELLÉ'), 'libellÉ');
  });

  it('orders by code points and bounds lengths', () => {
    assert.ok(orderByCodePoints('B', 'a') < 0);
    assert.ok(orderByCodePoints('ab', 'a') > 0);
    assert.ok(orderByCodePoints('\u{1F600}', '￿') > 0);
    assert.equal(orderByCodePoints('a', 'a'), 0);
    assert.equal(exceedsCodePoints('\u{1F600}\u{1F600}', 3), false);
    assert.equal(exceedsCodePoints('\u{1F600}\u{1F600}', 1), true);
    assert.equal(exceedsCodePoints('ab', 5), false);
  });
});
