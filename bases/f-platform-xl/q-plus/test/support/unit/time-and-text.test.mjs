import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import {
  civilFromDays,
  daysFromCivil,
  formatCivilDate,
  parseCivilDate,
} from '../../../src/modules/support/time/civil-calendar.mjs';
import { formatClock, parseQuarterClock, weekdayIndexOfDay } from '../../../src/modules/support/time/day-clock.mjs';
import { formatInstant, formatOptionalInstant, localDayOf, parseInstant } from '../../../src/modules/support/time/instants.mjs';
import {
  codePointLength,
  normalizeCommentBody,
  normalizeLineText,
  normalizeTagList,
} from '../../../src/modules/support/validation/text-normalization.mjs';
import { compareCodePoints, uniqueSortedTexts } from '../../../src/modules/support/shared/ordering.mjs';
import { basisPointsOrNull, roundHalfUp } from '../../../src/modules/support/shared/rounding.mjs';
import { cloneJsonValue } from '../../../src/modules/support/shared/json-copy.mjs';

describe('civil calendar', () => {
  test('round trips over the whole year range', () => {
    for (const date of ['0001-01-01', '1600-02-29', '1970-01-01', '2000-02-29', '9999-12-31']) {
      assert.equal(formatCivilDate(parseCivilDate(date)), date);
    }
    assert.equal(daysFromCivil(1970, 1, 1), 0);
    assert.deepEqual(civilFromDays(-1), { year: 1969, month: 12, day: 31 });
  });

  test('rejects impossible dates', () => {
    for (const date of ['2026-02-29', '1900-02-29', '2026-13-01', '2026-00-10', '2026-04-31', '26-01-01', '2026-1-01']) {
      assert.equal(parseCivilDate(date), null, date);
    }
  });
});

describe('instants and clocks', () => {
  test('instant parsing is strict', () => {
    assert.equal(parseInstant('1970-01-01T00:00:00Z'), 0);
    for (const text of ['2026-01-01T24:00:00Z', '2026-01-01T00:60:00Z', '2026-01-01T00:00:60Z', '2026-01-01 00:00:00Z', 12, '0000-01-01T00:00:00Z']) {
      assert.equal(parseInstant(text), null, String(text));
    }
    assert.equal(formatOptionalInstant(null), null);
    assert.equal(formatInstant(parseInstant('2026-11-04T07:08:09Z')), '2026-11-04T07:08:09Z');
    assert.equal(localDayOf(parseInstant('2026-01-01T23:30:00Z'), 60), parseCivilDate('2026-01-02'));
  });

  test('quarter clocks', () => {
    assert.equal(parseQuarterClock('23:45', { allowEndOfDay: false }), 1425);
    assert.equal(parseQuarterClock('24:00', { allowEndOfDay: true }), 1440);
    assert.equal(parseQuarterClock('24:00', { allowEndOfDay: false }), null);
    assert.equal(parseQuarterClock(900, { allowEndOfDay: true }), null);
    assert.equal(parseQuarterClock('9:00', { allowEndOfDay: true }), null);
    assert.equal(formatClock(1440), '24:00');
    assert.equal(weekdayIndexOfDay(0), 3);
    assert.equal(weekdayIndexOfDay(-4), 6);
  });
});

describe('text normalisation', () => {
  test('lines collapse blanks after NFC', () => {
    assert.equal(normalizeLineText('  é\t\r\n x ', 1, 10), 'é x');
    assert.throws(() => normalizeLineText('a\u007Fb', 0, 10), { code: 'INVALID_ARGUMENT' });
    assert.throws(() => normalizeLineText(5, 0, 10), { code: 'INVALID_ARGUMENT' });
    assert.equal(normalizeLineText('   ', 0, 10), '');
  });

  test('bodies keep inner blanks', () => {
    assert.equal(normalizeCommentBody('\t a  \r\n b\t'), 'a  \n b');
    assert.throws(() => normalizeCommentBody(['x']), { code: 'INVALID_ARGUMENT' });
    assert.throws(() => normalizeCommentBody('a\u0000'), { code: 'INVALID_ARGUMENT' });
  });

  test('tags are deduplicated and sorted; code points counted', () => {
    assert.deepEqual(normalizeTagList(['b', 'a-1', 'b']), ['a-1', 'b']);
    assert.equal(codePointLength('😀a'), 2);
    assert.throws(() => normalizeTagList(['x'.repeat(33)]), { code: 'INVALID_ARGUMENT' });
  });
});

describe('shared helpers', () => {
  test('code point ordering differs from UTF-16 ordering', () => {
    assert.ok(compareCodePoints('｡', '😀') < 0);
    assert.ok(compareCodePoints('ab', 'a') > 0);
    assert.equal(compareCodePoints('x', 'x'), 0);
    assert.deepEqual(uniqueSortedTexts(['b', 'B', 'b']), ['B', 'b']);
  });

  test('half-up rounding and basis points', () => {
    assert.equal(roundHalfUp(5, 2), 3);
    assert.equal(roundHalfUp(4, 3), 1);
    assert.equal(basisPointsOrNull(1, 3), 3333);
    assert.equal(basisPointsOrNull(2, 3), 6667);
    assert.equal(basisPointsOrNull(0, 0), null);
  });

  test('json copy', () => {
    assert.equal(cloneJsonValue(undefined), undefined);
    assert.deepEqual(cloneJsonValue({ a: [1] }), { a: [1] });
  });
});
