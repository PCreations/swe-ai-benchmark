import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, seedU1, INVALID, FAILED } from '../notifications-harness.mjs';

const DEFAULT_CATEGORIES = [
  { category: 'account', channels: ['email', 'inapp'], digest: 'immediate' },
  { category: 'billing', channels: ['email', 'inapp'], digest: 'immediate' },
  { category: 'security', channels: ['email', 'sms'], digest: 'immediate' },
  { category: 'activity', channels: ['push', 'inapp'], digest: 'immediate' },
  { category: 'marketing', channels: [], digest: 'immediate' },
];

test('get_preferences: defaults for an unknown recipient', () => {
  const { call } = createHarness();
  assert.deepEqual(call('notifications.get_preferences', { org: 'acme', recipient: 'zz' }), {
    ok: true, recipient: 'zz', locale: null, utc_offset_minutes: 0, quiet_hours: null, digest_hour: 8, categories: DEFAULT_CATEGORIES, customized: false,
  });
  assert.deepEqual(call('notifications.get_preferences', { org: 'acme' }), INVALID);
});

test('set_preferences: doc example (§7.6)', () => {
  const { call } = createHarness();
  const expected = {
    ok: true, recipient: 'u1', locale: 'de', utc_offset_minutes: 60, quiet_hours: { start: '22:00', end: '07:30' }, digest_hour: 8,
    categories: DEFAULT_CATEGORIES.map((entry) => (entry.category === 'billing' ? { category: 'billing', channels: ['email', 'sms', 'inapp'], digest: 'daily' } : entry)),
    customized: true,
  };
  assert.deepEqual(seedU1(call), expected);
  assert.deepEqual(call('notifications.get_preferences', { org: 'acme', recipient: 'u1' }), expected);
});

test('set_preferences: empty call only sets customized; null clears', () => {
  const { call } = createHarness();
  assert.equal(call('notifications.set_preferences', { org: 'acme', recipient: 'u9' }).customized, true);
  seedU1(call);
  const cleared = call('notifications.set_preferences', { org: 'acme', recipient: 'u1', locale: null, quiet_hours: null, digest_hour: 0 });
  assert.equal(cleared.locale, null);
  assert.equal(cleared.quiet_hours, null);
  assert.equal(cleared.digest_hour, 0);
  assert.equal(cleared.utc_offset_minutes, 60);
  assert.equal(cleared.categories[1].digest, 'daily');
});

test('set_preferences: FAILED_PRECONDITION on security invariants (doc)', () => {
  const { call } = createHarness();
  assert.deepEqual(call('notifications.set_preferences', { org: 'acme', recipient: 'u2', categories: [{ category: 'security', channels: ['sms'], digest: 'immediate' }] }), FAILED);
  assert.deepEqual(call('notifications.set_preferences', { org: 'acme', recipient: 'u2', categories: [{ category: 'security', channels: ['email'], digest: 'daily' }] }), FAILED);
  assert.deepEqual(call('notifications.get_preferences', { org: 'acme', recipient: 'u2' }).customized, false);
});

test('set_preferences: INVALID_ARGUMENT', () => {
  const { call } = createHarness();
  const variants = [
    { utc_offset_minutes: 7 }, { utc_offset_minutes: 855 }, { utc_offset_minutes: -735 }, { utc_offset_minutes: null },
    { quiet_hours: { start: '22:00', end: '22:00' } }, { quiet_hours: { start: '24:00', end: '01:00' } },
    { quiet_hours: { start: '22:00' } }, { quiet_hours: { start: '22:00', end: '07:00', tz: 1 } },
    { digest_hour: 24 }, { digest_hour: null }, { locale: 'nl' },
    { categories: [{ category: 'billing', channels: ['email', 'email'], digest: 'daily' }] },
    { categories: [{ category: 'billing', channels: [], digest: 'weekly' }] },
    { categories: [{ category: 'billing', channels: [] }] },
    { categories: [{ category: 'billing', channels: [], digest: 'daily' }, { category: 'billing', channels: [], digest: 'daily' }] },
    { categories: null },
  ];
  for (const variant of variants) {
    assert.deepEqual(call('notifications.set_preferences', { org: 'acme', recipient: 'u1', ...variant }), INVALID, JSON.stringify(variant));
  }
});

test('set_preferences: offsets bounds are inclusive', () => {
  const { call } = createHarness();
  assert.equal(call('notifications.set_preferences', { org: 'acme', recipient: 'a', utc_offset_minutes: -720 }).ok, true);
  assert.equal(call('notifications.set_preferences', { org: 'acme', recipient: 'b', utc_offset_minutes: 840 }).ok, true);
});
