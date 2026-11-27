import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { reviewCandidate } from '../../../src/modules/staff/shifts/candidate-checks.mjs';
import { restIsSufficient, restNeighbours } from '../../../src/modules/staff/shifts/rest-rule.mjs';
import { measureShift, shiftDuration, shiftsOverlap } from '../../../src/modules/staff/shifts/shift-metrics.mjs';
import { computeWeeklyPay } from '../../../src/modules/staff/payroll/pay-calculator.mjs';
import { splitOvertime, splitOvertimeTiers } from '../../../src/modules/staff/payroll/overtime-split.mjs';
import { csvLine, escapeCsvField } from '../../../src/modules/staff/planning/schedule-csv.mjs';
import { compareViolations } from '../../../src/modules/staff/compliance/violation-scan.mjs';
import { keysetPage } from '../../../src/modules/staff/shared/keyset-page.mjs';
import { roundHalfUpRatio } from '../../../src/modules/staff/shared/half-up.mjs';
import { compareByCodePoints, dedupeAndSort } from '../../../src/modules/staff/shared/text-order.mjs';
import { copyJson } from '../../../src/modules/staff/shared/deep-copy.mjs';
import { StaffError, isStaffError } from '../../../src/modules/staff/shared/staff-errors.mjs';
import { createDefaultRules, mergeRules } from '../../../src/modules/staff/rules/labour-rules.mjs';
import { normalizeEmployeeName } from '../../../src/modules/staff/validation/name-normalizer.mjs';
import { isDocumentedStaffError } from '../../../src/modules/staff/application/operation-catalog.mjs';

const record = (id, date, start, end, extra = {}) => ({
  shift_id: id,
  employee_id: 'E',
  date,
  start,
  end,
  break_minutes: 0,
  skill: null,
  forced: false,
  ...extra,
});
const employee = { employee_id: 'E', status: 'active', skills: ['bar'] };

describe('shift metrics and rest', () => {
  test('duration wraps to the next day', () => {
    assert.equal(shiftDuration(600, 600), 1440);
    assert.equal(shiftDuration(1380, 60), 120);
    assert.equal(shiftDuration(0, 1440), 1440);
  });

  test('overlap is strict', () => {
    const a = measureShift(record('a', '2026-11-02', '08:00', '12:00'));
    const b = measureShift(record('b', '2026-11-02', '12:00', '13:00'));
    assert.equal(shiftsOverlap(a, b), false);
    assert.equal(shiftsOverlap(a, measureShift(record('c', '2026-11-02', '11:00', '11:30'))), true);
  });

  test('neighbours are found on both sides', () => {
    const others = ['2026-11-01', '2026-11-03', '2026-11-05'].map((date, i) => measureShift(record(`s${i}`, date, '08:00', '12:00')));
    const candidate = measureShift(record('x', '2026-11-04', '08:00', '12:00'));
    const { previous, next } = restNeighbours(candidate, others);
    assert.deepEqual([previous.shiftId, next.shiftId], ['s1', 's2']);
    assert.equal(restIsSufficient(candidate, others, 1200), true);
    assert.equal(restIsSufficient(candidate, others, 1201), false);
  });

  test('candidate review returns metrics and enforces C2 before C3', () => {
    const rules = createDefaultRules();
    const ok = reviewCandidate({ candidate: record('x', '2026-11-02', '08:00', '09:00'), employee, others: [], rules, force: false });
    assert.equal(ok.workedMinutes, 60);
    const bad = { candidate: record('x', '2026-11-02', '08:00', '09:00', { skill: 'chef', break_minutes: 60 }), employee, others: [], rules, force: false };
    assert.throws(() => reviewCandidate(bad), { code: 'FAILED_PRECONDITION' });
  });
});

describe('pay', () => {
  test('splits and tiers', () => {
    assert.deepEqual(splitOvertime(100, 120), { regular: 100, overtime: 0 });
    assert.deepEqual(splitOvertimeTiers(100, 30), { tier1: 30, tier2: 70 });
  });

  test('total rounded once, overtime by difference', () => {
    const pay = computeWeeklyPay({ worked: 2430, contract: 2100, tier1Size: 480, rateCents: 1500 });
    assert.deepEqual(pay, {
      regularMinutes: 2100,
      tier1Minutes: 330,
      tier2Minutes: 0,
      regularPayCents: 52500,
      overtimePayCents: 10313,
      totalPayCents: 62813,
    });
    assert.equal(computeWeeklyPay({ worked: 0, contract: 0, tier1Size: 0, rateCents: 1 }).totalPayCents, 0);
    assert.equal(roundHalfUpRatio(1, 2), 1);
    assert.equal(roundHalfUpRatio(1, 3), 0);
  });
});

describe('formatting helpers', () => {
  test('CSV escaping', () => {
    assert.equal(escapeCsvField('a,b'), '"a,b"');
    assert.equal(escapeCsvField('say "hi"'), '"say ""hi"""');
    assert.equal(escapeCsvField('line\nbreak'), '"line\nbreak"');
    assert.equal(escapeCsvField('cr\r'), '"cr\r"');
    assert.equal(escapeCsvField('plain'), 'plain');
    assert.equal(csvLine(['a', 'b']), 'a,b\r\n');
  });

  test('violation ordering', () => {
    const v = (type, shiftId) => ({ type, employee_id: 'E', shift_id: shiftId, minutes: 0, limit: 0 });
    const sorted = [v('weekly_max', null), v('rest', 'b'), v('rest', 'a'), v('max_shift', 'z')].sort(compareViolations);
    assert.deepEqual(sorted.map((x) => `${x.type}:${x.shift_id}`), ['max_shift:z', 'rest:a', 'rest:b', 'weekly_max:null']);
    assert.equal(compareViolations(v('rest', null), v('rest', 'a')), 1);
    assert.equal(compareViolations(v('rest', 'a'), v('rest', null)), -1);
  });

  test('keyset page', () => {
    const page = keysetPage(['a', 'b', 'c'], { keyOf: (x) => x, cursor: undefined, limit: 2 });
    assert.deepEqual(page, { items: ['a', 'b'], nextCursor: 'b' });
    assert.deepEqual(keysetPage(['a'], { keyOf: (x) => x, cursor: 'a', limit: 2 }), { items: [], nextCursor: null });
  });
});

describe('shared and rules', () => {
  test('ordering, copies, errors', () => {
    assert.ok(compareByCodePoints('￿', '😀') < 0);
    assert.equal(compareByCodePoints('a', 'a'), 0);
    assert.ok(compareByCodePoints('ab', 'a') > 0);
    assert.deepEqual(dedupeAndSort(['b', 'a', 'b']), ['a', 'b']);
    assert.equal(copyJson(undefined), undefined);
    assert.equal(isStaffError(new StaffError('CONFLICT')), true);
    assert.equal(new StaffError('CONFLICT').message, 'CONFLICT');
    assert.equal(isStaffError(new TypeError('x')), false);
  });

  test('rules merge keeps unspecified values', () => {
    const merged = mergeRules(createDefaultRules(), { min_rest_minutes: 0, max_shift_minutes: undefined });
    assert.equal(merged.min_rest_minutes, 0);
    assert.equal(merged.max_shift_minutes, 600);
  });

  test('names are NFC-normalised', () => {
    assert.equal(normalizeEmployeeName('é\r\nz'), 'é z');
  });

  test('error catalog', () => {
    assert.equal(isDocumentedStaffError('staff.add_shift', 'CONFLICT'), true);
    assert.equal(isDocumentedStaffError('staff.get_rules', 'NOT_FOUND'), false);
    assert.equal(isDocumentedStaffError('staff.unknown', 'INVALID_ARGUMENT'), false);
  });
});
