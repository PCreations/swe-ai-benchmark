import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { escapeCsvField, hoursCell, integerCell, moneyCell, percentCell, textCell } from '../../../src/modules/reports/format/csv-cells.mjs';
import { renderCsvDocument } from '../../../src/modules/reports/format/csv-document.mjs';
import { sliceReportPage } from '../../../src/modules/reports/format/pagination.mjs';
import { basisPointsOrNull, roundHalfUp, roundedAverageOrNull } from '../../../src/modules/reports/shared/rounding.mjs';

describe('CSV cells (doc §2.6)', () => {
  it('writes amounts, percentages and hours', () => {
    assert.deepEqual([123456, -5, 0, -100].map(moneyCell), ['1234.56', '-0.05', '0.00', '-1.00']);
    assert.deepEqual([3333, 10000, null].map(percentCell), ['33.33', '100.00', '']);
    assert.deepEqual([450, 25, 930, null].map(hoursCell), ['7.50', '0.42', '15.50', '']);
    assert.deepEqual([-3, null].map(integerCell), ['-3', '']);
    assert.equal(textCell(null), '');
  });

  it('quotes fields containing separators, quotes or line breaks', () => {
    assert.equal(escapeCsvField('plain'), 'plain');
    assert.equal(escapeCsvField('a,b'), '"a,b"');
    assert.equal(escapeCsvField('say "hi"'), '"say ""hi"""');
    assert.equal(escapeCsvField('l1\nl2'), '"l1\nl2"');
    assert.equal(escapeCsvField('cr\r'), '"cr\r"');
  });

  it('ends every line with CRLF', () => {
    assert.equal(renderCsvDocument(['row_type', 'x'], [['total', '1']]), 'row_type,x\r\ntotal,1\r\n');
  });
});

describe('rounding and paging', () => {
  it('rounds half up', () => {
    assert.equal(roundHalfUp(1, 2), 1);
    assert.equal(roundHalfUp(1, 3), 0);
    assert.equal(basisPointsOrNull(1, 3), 3333);
    assert.equal(basisPointsOrNull(1, 0), null);
    assert.equal(roundedAverageOrNull(5, 0), null);
  });

  it('slices pages by rank', () => {
    assert.deepEqual(sliceReportPage([1, 2, 3], null, 2), { page: [1, 2], nextCursor: 'r:2' });
    assert.deepEqual(sliceReportPage([1, 2, 3], 'r:2', 2), { page: [3], nextCursor: null });
    assert.deepEqual(sliceReportPage([1, 2, 3], 'r:3', 2), { page: [], nextCursor: null });
  });
});
