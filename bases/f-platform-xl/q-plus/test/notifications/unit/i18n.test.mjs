import { test } from 'node:test';
import assert from 'node:assert/strict';
import { pluralCategory, pickPluralForm } from '../../../src/modules/notifications/i18n/plural-rules.mjs';
import { formatInteger, groupDigits } from '../../../src/modules/notifications/i18n/number-format.mjs';
import { formatMoney } from '../../../src/modules/notifications/i18n/money-format.mjs';
import { parseCalendarDate, isLeapYear } from '../../../src/modules/notifications/i18n/calendar-date.mjs';
import { formatLongDate } from '../../../src/modules/notifications/i18n/date-format.mjs';
import { digestSubject } from '../../../src/modules/notifications/i18n/digest-phrases.mjs';
import { profileOf } from '../../../src/modules/notifications/i18n/locale-profiles.mjs';

const S = ' ';
const NB = ' ';

test('plural categories (§5.2 examples)', () => {
  assert.equal(pluralCategory('fr', 0), 'one');
  assert.equal(pluralCategory('it', 0), 'other');
  assert.equal(pluralCategory('es', 1), 'one');
  assert.equal(pluralCategory('fr', 2000000), 'many');
  assert.equal(pluralCategory('en', 2000000), 'other');
  for (const locale of ['fr', 'en', 'de', 'es', 'it', 'pt']) assert.equal(pluralCategory(locale, -1), 'one', locale);
  assert.equal(pluralCategory('pt', 0), 'one');
  assert.equal(pluralCategory('es', 0), 'other');
  assert.equal(pluralCategory('it', -3000000), 'many');
  assert.equal(pluralCategory('de', 1000000), 'other');
  assert.equal(pluralCategory('fr', 1500000), 'other');
});

test('plural form falls back to other', () => {
  assert.equal(pickPluralForm({ other: 'o' }, 'many'), 'o');
  assert.equal(pickPluralForm({ one: '1', other: 'o' }, 'one'), '1');
});

test('number grouping table (§5.3)', () => {
  const table = {
    fr: ['1' + S + '234', '12' + S + '345', '-1' + S + '234' + S + '567'],
    en: ['1,234', '12,345', '-1,234,567'],
    de: ['1.234', '12.345', '-1.234.567'],
    es: ['1234', '12.345', '-1.234.567'],
    it: ['1.234', '12.345', '-1.234.567'],
    pt: ['1.234', '12.345', '-1.234.567'],
  };
  for (const [locale, expected] of Object.entries(table)) {
    assert.deepEqual([formatInteger(locale, 1234), formatInteger(locale, 12345), formatInteger(locale, -1234567)], expected, locale);
  }
  assert.equal(formatInteger('en', 999), '999');
  assert.equal(formatInteger('en', 0), '0');
  assert.equal(groupDigits('1234567', '_'), '1_234_567');
});

test('money table (§5.4)', () => {
  assert.equal(formatMoney('en', 123456), '€1,234.56');
  assert.equal(formatMoney('en', -5), '-€0.05');
  assert.equal(formatMoney('fr', 123456), '1' + S + '234,56' + NB + '€');
  assert.equal(formatMoney('de', 123456), '1.234,56' + NB + '€');
  assert.equal(formatMoney('es', 123456), '1234,56' + NB + '€');
  assert.equal(formatMoney('pt', -5), '-0,05' + NB + '€');
  assert.equal(formatMoney('it', 100), '1,00' + NB + '€');
});

test('calendar dates (§5.5)', () => {
  assert.ok(parseCalendarDate('2024-02-29'));
  assert.equal(parseCalendarDate('2023-02-29'), undefined);
  assert.equal(parseCalendarDate('1900-02-29'), undefined);
  assert.ok(parseCalendarDate('2000-02-29'));
  assert.equal(parseCalendarDate('0000-01-01'), undefined);
  assert.ok(parseCalendarDate('0001-01-01'));
  assert.equal(parseCalendarDate('2026-13-01'), undefined);
  assert.equal(parseCalendarDate('2026-04-31'), undefined);
  assert.equal(parseCalendarDate('2026-4-01'), undefined);
  assert.equal(parseCalendarDate('2026-04-01 '), undefined);
  assert.equal(isLeapYear(2100), false);
});

test('long dates per language (§5.5 table)', () => {
  const april = parseCalendarDate('2026-04-01');
  const november = parseCalendarDate('2026-11-24');
  const table = {
    fr: ['1er avril 2026', '24 novembre 2026'],
    en: ['April 1, 2026', 'November 24, 2026'],
    de: ['1. April 2026', '24. November 2026'],
    es: ['1 de abril de 2026', '24 de noviembre de 2026'],
    it: ['1 aprile 2026', '24 novembre 2026'],
    pt: ['1 de abril de 2026', '24 de novembro de 2026'],
  };
  for (const [locale, expected] of Object.entries(table)) {
    assert.deepEqual([formatLongDate(locale, april), formatLongDate(locale, november)], expected, locale);
  }
  assert.equal(formatLongDate('fr', parseCalendarDate('0099-08-02')), '2 août 0099');
});

test('digest subjects (§6.4 table)', () => {
  assert.equal(digestSubject('fr', 1), '1 nouvelle notification');
  assert.equal(digestSubject('fr', 1000000), '1' + S + '000' + S + '000 de nouvelles notifications');
  assert.equal(digestSubject('en', 2), '2 new notifications');
  assert.equal(digestSubject('de', 1), '1 neue Benachrichtigung');
  assert.equal(digestSubject('es', 3), '3 notificaciones nuevas');
  assert.equal(digestSubject('it', 3), '3 nuove notifiche');
  assert.equal(digestSubject('pt', 1), '1 nova notificação');
  assert.equal(digestSubject('en', 1000000), '1,000,000 new notifications');
});

test('unsupported locale is a programming error', () => {
  assert.throws(() => profileOf('nl'), TypeError);
});
