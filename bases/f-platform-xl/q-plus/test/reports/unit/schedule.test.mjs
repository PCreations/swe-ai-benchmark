import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
  dueOccurrences, firstOccurrenceAfter, firstOccurrenceAtOrAfter, lastOccurrenceIndex, occurrenceAt,
} from '../../../src/modules/reports/definitions/schedule-occurrences.mjs';

const MONTHLY = { every: 'month', start: '2026-01-31T00:00:00Z' };
const WEEKLY = { every: 'week', start: '2026-11-02T06:00:00Z' };

describe('schedule occurrences (doc §4.2)', () => {
  it('computes monthly occurrences from start, clamped to month ends', () => {
    assert.deepEqual([1, 2, 10, 11].map((index) => occurrenceAt(MONTHLY, index)), [
      '2026-02-28T00:00:00Z', '2026-03-31T00:00:00Z', '2026-11-30T00:00:00Z', '2026-12-31T00:00:00Z',
    ]);
  });

  it('finds the next occurrence at or after, and strictly after, an instant', () => {
    assert.equal(firstOccurrenceAtOrAfter(WEEKLY, '2026-11-15T12:00:00Z'), '2026-11-16T06:00:00Z');
    assert.equal(firstOccurrenceAtOrAfter(WEEKLY, '2026-11-16T06:00:00Z'), '2026-11-16T06:00:00Z');
    assert.equal(firstOccurrenceAfter(WEEKLY, '2026-11-16T06:00:00Z'), '2026-11-23T06:00:00Z');
    assert.equal(firstOccurrenceAtOrAfter(WEEKLY, '2026-01-01T00:00:00Z'), WEEKLY.start);
    assert.equal(firstOccurrenceAfter(MONTHLY, '2026-12-31T00:00:00Z'), '2027-01-31T00:00:00Z');
  });

  it('indexes occurrences and counts the due ones', () => {
    assert.equal(lastOccurrenceIndex(MONTHLY, '2026-01-30T23:59:59Z'), -1);
    assert.equal(lastOccurrenceIndex(MONTHLY, '2026-11-15T12:00:00Z'), 9);
    assert.deepEqual(dueOccurrences(WEEKLY, '2026-11-23T06:00:00Z', '2026-12-31T00:00:00Z'), { count: 6, latest: '2026-12-28T06:00:00Z' });
    assert.deepEqual(dueOccurrences({ every: 'day', start: '2026-01-01T10:00:00Z' }, '2026-01-01T10:00:00Z', '2026-01-01T10:00:00Z'), {
      count: 1, latest: '2026-01-01T10:00:00Z',
    });
  });
});
