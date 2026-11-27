import { test } from 'node:test';
import assert from 'node:assert/strict';
import { fold, foldTokens, normText } from '../../../src/modules/crm/shared/text.mjs';
import { daysFromCivil, instantToEpochSeconds, isLeapYear, isValidDate, isValidInstant, secondsBetween } from '../../../src/modules/crm/shared/calendar.mjs';
import { codePointLength, compareCodePoints, sortedUniqueStrings } from '../../../src/modules/crm/shared/ordering.mjs';
import { lowerAscii, trimFormatSpaces } from '../../../src/modules/crm/shared/whitespace.mjs';
import { isIdentifier } from '../../../src/modules/crm/shared/identifiers.mjs';
import { CrmError, ensureCrm, isCrmError } from '../../../src/modules/crm/shared/errors.mjs';

test('normText (§2.4)', () => {
  assert.equal(normText('  Durand   Industries '), 'Durand Industries');
  assert.equal(normText('a\t\r\nb'), 'a b');
  assert.equal(normText(' a'), ' a');
  assert.equal(normText('é'), 'é');
});

test('fold and tokens (§2.5)', () => {
  assert.equal(fold('Hélène'), 'helene');
  assert.equal(fold('Jean-Luc'), 'jean luc');
  assert.equal(fold("O'Neil"), 'o neil');
  assert.equal(fold('Müller'), 'muller');
  assert.equal(fold('ß'), '');
  assert.equal(fold('  -A- '), 'a');
  assert.deepEqual(foldTokens('Jean-Luc  Picard'), ['jean', 'luc', 'picard']);
  assert.deepEqual(foldTokens('!!'), []);
});

test('calendar validation and arithmetic', () => {
  assert.equal(isLeapYear(2000), true);
  assert.equal(isLeapYear(1900), false);
  assert.equal(isLeapYear(2024), true);
  assert.equal(isValidDate('2024-02-29'), true);
  assert.equal(isValidDate('2025-02-29'), false);
  assert.equal(isValidDate('2025-04-31'), false);
  assert.equal(isValidDate('2025-13-01'), false);
  assert.equal(isValidDate(20250101), false);
  assert.equal(isValidInstant('2026-03-02T23:59:59Z'), true);
  assert.equal(isValidInstant('2026-03-02T23:60:00Z'), false);
  assert.equal(isValidInstant('2026-03-02T23:00:60Z'), false);
  assert.equal(isValidInstant('2026-03-02 23:00:00Z'), false);
  assert.equal(isValidInstant('2026-02-30T00:00:00Z'), false);
  assert.equal(daysFromCivil(1970, 1, 1), 0);
  assert.equal(daysFromCivil(2000, 3, 1), 11017);
  assert.equal(instantToEpochSeconds('2026-03-02T09:00:00Z'), 1772442000);
  assert.equal(secondsBetween('2026-04-01T00:00:00Z', '2026-03-02T00:00:00Z'), 30 * 86400);
});

test('code point ordering', () => {
  assert.ok(compareCodePoints('B', 'a') < 0);
  assert.ok(compareCodePoints('a', 'ab') < 0);
  assert.equal(compareCodePoints('ab', 'ab'), 0);
  assert.ok(compareCodePoints('￿', '\u{10000}') < 0);
  assert.ok(compareCodePoints('\u{10000}x', '\u{10000}') > 0);
  assert.equal(codePointLength('a\u{1F600}b'), 3);
  assert.deepEqual(sortedUniqueStrings(['b', 'a', 'b']), ['a', 'b']);
});

test('whitespace, identifiers, errors', () => {
  assert.equal(trimFormatSpaces(' \t a b \r\n'), 'a b');
  assert.equal(lowerAscii('ÀBc'), 'Àbc');
  assert.equal(isIdentifier('a-B_9'), true);
  assert.equal(isIdentifier('x'.repeat(65)), false);
  assert.equal(isIdentifier('a:b'), false);
  assert.equal(isIdentifier(12), false);
  assert.throws(() => ensureCrm(false, 'NOT_FOUND'), (e) => isCrmError(e) && e.code === 'NOT_FOUND');
  assert.equal(isCrmError(new Error('x')), false);
  assert.equal(new CrmError('CONFLICT').name, 'CrmError');
});
