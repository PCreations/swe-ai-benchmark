import { test } from 'node:test';
import assert from 'node:assert/strict';
import { instantToSeconds, secondsToInstant } from '../../../src/modules/notifications/time/utc-instant.mjs';
import { daysFromCivil, civilFromDays } from '../../../src/modules/notifications/time/civil-days.mjs';
import { nextLocalTimeOfDay, nextLocalHour, localMinuteOfDay, positiveModulo } from '../../../src/modules/notifications/time/local-clock.mjs';
import { minuteIsQuiet, isWithinQuietHours, clockToMinutes } from '../../../src/modules/notifications/time/quiet-hours.mjs';
import { planDelivery } from '../../../src/modules/notifications/domain/sending/delivery-planner.mjs';
import { defaultPreferences } from '../../../src/modules/notifications/domain/preferences/default-preferences.mjs';
import { groupForDigests } from '../../../src/modules/notifications/scheduler/flush-planner.mjs';
import { formatDigestId, digestLine } from '../../../src/modules/notifications/domain/digests/digest.mjs';
import { decodeNotificationsState } from '../../../src/modules/notifications/infrastructure/state-codec.mjs';
import { guardOperation } from '../../../src/modules/notifications/application/operation-boundary.mjs';
import { NotificationError, isNotificationError, conflict } from '../../../src/modules/notifications/errors/notification-error.mjs';

const at = (text) => instantToSeconds(text);

test('instants round-trip, including leap days and early years', () => {
  for (const text of ['1970-01-01T00:00:00Z', '2024-02-29T23:59:59Z', '0001-01-01T00:00:00Z', '9999-12-31T23:59:59Z', '1969-12-31T12:00:00Z']) {
    assert.equal(secondsToInstant(instantToSeconds(text)), text);
  }
  assert.equal(daysFromCivil(1970, 1, 1), 0);
  assert.deepEqual(civilFromDays(-1), { year: 1969, month: 12, day: 31 });
  assert.throws(() => instantToSeconds('2026-01-01'), TypeError);
});

test('local clock and next occurrences (§6.2 example)', () => {
  const now = at('2026-03-02T22:30:00Z');
  assert.equal(localMinuteOfDay(now, 60), 23 * 60 + 30);
  assert.equal(secondsToInstant(nextLocalTimeOfDay(now, 60, clockToMinutes('07:30'))), '2026-03-03T06:30:00Z');
  assert.equal(secondsToInstant(nextLocalTimeOfDay(now, 60, 8 * 60)), '2026-03-03T07:00:00Z');
  assert.equal(secondsToInstant(nextLocalTimeOfDay(at('2026-03-03T07:00:00Z'), 60, 8 * 60)), '2026-03-04T07:00:00Z');
  assert.equal(secondsToInstant(nextLocalHour(at('2026-06-02T01:20:00Z'), -180)), '2026-06-02T02:00:00Z');
  assert.equal(secondsToInstant(nextLocalHour(at('2026-06-02T02:00:00Z'), -180)), '2026-06-02T03:00:00Z');
  assert.equal(secondsToInstant(nextLocalHour(at('2026-06-02T02:10:00Z'), 345)), '2026-06-02T02:15:00Z');
  assert.equal(positiveModulo(-1, 60), 59);
});

test('quiet hours: seconds ignored, both directions', () => {
  assert.equal(minuteIsQuiet(479, 420, 480), true);
  assert.equal(minuteIsQuiet(480, 420, 480), false);
  assert.equal(minuteIsQuiet(1320, 1320, 450), true);
  assert.equal(minuteIsQuiet(449, 1320, 450), true);
  assert.equal(minuteIsQuiet(450, 1320, 450), false);
  assert.equal(isWithinQuietHours({ start: '07:00', end: '08:00' }, at('2026-01-01T07:59:59Z'), 0), true);
});

test('delivery planner rules in order', () => {
  const preferences = { ...defaultPreferences('r'), quiet_hours: { start: '00:00', end: '06:00' } };
  const base = { category: 'billing', digest: 'immediate', preferences, at: '2026-01-01T01:00:00Z' };
  assert.deepEqual(planDelivery({ ...base, channel: 'push' }), { status: 'deferred', release_at: '2026-01-01T06:00:00Z' });
  assert.deepEqual(planDelivery({ ...base, channel: 'inapp' }), { status: 'sent', release_at: null });
  assert.deepEqual(planDelivery({ ...base, channel: 'email' }), { status: 'sent', release_at: null });
  assert.deepEqual(planDelivery({ ...base, channel: 'email', digest: 'daily' }), { status: 'digest_pending', release_at: '2026-01-01T08:00:00Z' });
  assert.deepEqual(planDelivery({ ...base, channel: 'sms', digest: 'hourly' }), { status: 'deferred', release_at: '2026-01-01T06:00:00Z' });
  assert.deepEqual(planDelivery({ ...base, channel: 'sms', category: 'security' }), { status: 'sent', release_at: null });
});

test('digest helpers', () => {
  assert.equal(formatDigestId(1), 'DG-000001');
  assert.equal(formatDigestId(1234567), 'DG-1234567');
  assert.equal(digestLine({ subject: '', body: 'x'.repeat(80) }), '- ' + 'x'.repeat(59) + '…');
  const n = (seq, recipient) => ({ notification: { seq, recipient, category: 'billing' }, delivery: { release_at: 't' } });
  const groups = groupForDigests([n(1, 'a'), n(2, 'b'), n(3, 'a')]);
  assert.deepEqual(groups.map((g) => g.members.map((m) => m.notification.seq)), [[1, 3], [2]]);
});

test('codec and boundary', () => {
  assert.equal(decodeNotificationsState(undefined).size, 0);
  assert.equal(decodeNotificationsState({}).size, 0);
  assert.deepEqual(guardOperation(() => { throw conflict(); }), { ok: false, error: 'CONFLICT' });
  assert.throws(() => guardOperation(() => { throw new RangeError('defect'); }), RangeError);
  assert.equal(isNotificationError(new NotificationError('OTHER')), false);
  assert.equal(new NotificationError('CONFLICT', 'why').message, 'CONFLICT: why');
});
