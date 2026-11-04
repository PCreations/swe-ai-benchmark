import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, seedDocumentation, INVALID, NOT_FOUND, CONFLICT } from '../settings-harness.mjs';

function seeded() {
  const harness = createHarness();
  seedDocumentation(harness.call);
  harness.call('settings.set', { org: 'acme', key: 'booking.max_days', scope: 'site', scope_id: 'paris', value: 60, actor: 'bob' });
  harness.call('settings.set', { org: 'acme', key: 'booking.max_days', scope: 'user', scope_id: 'u7', value: 90, actor: 'bob' });
  return harness;
}

const target = { org: 'acme', key: 'booking.max_days', scope: 'user', scope_id: 'u7', actor: 'admin' };

test('unset: removes the override and bumps the revision', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.unset', target), { ok: true, key: 'booking.max_days', scope: 'user', scope_id: 'u7', revision: 4 });
  assert.equal(call('settings.resolve', { org: 'acme', key: 'booking.max_days', user: 'u7' }).source, 'default');
});

test('unset: allowed on a locked setting', () => {
  const { call } = seeded();
  call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: true, actor: 'admin' });
  assert.equal(call('settings.unset', target).ok, true);
});

test('unset: org level answers scope_id null', () => {
  const { call } = seeded();
  call('settings.set', { org: 'acme', key: 'booking.max_days', scope: 'org', value: 7, actor: 'bob' });
  assert.equal(call('settings.unset', { org: 'acme', key: 'booking.max_days', scope: 'org', actor: 'a' }).scope_id, null);
});

test('unset: NOT_FOUND for unknown key or missing override', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.unset', { ...target, key: 'nope' }), NOT_FOUND);
  assert.deepEqual(call('settings.unset', { ...target, scope_id: 'u8' }), NOT_FOUND);
});

test('unset: CONFLICT precedes the missing override check', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.unset', { ...target, scope_id: 'u8', expected_revision: 9 }), CONFLICT);
});

test('unset: INVALID_ARGUMENT', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.unset', { ...target, scope_id: undefined }), INVALID);
  assert.deepEqual(call('settings.unset', { ...target, scope: 'org' }), INVALID);
});

test('set_lock: doc example at revision 3 then idempotent call', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: true, actor: 'admin' }),
    { ok: true, key: 'booking.max_days', locked: true, revision: 4, changed: true });
  assert.deepEqual(call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: true, actor: 'admin' }),
    { ok: true, key: 'booking.max_days', locked: true, revision: 4, changed: false });
  const unlocked = call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: false, actor: 'admin' });
  assert.equal(unlocked.revision, 5);
  const [entry] = call('settings.history', { org: 'acme', limit: 1 }).entries;
  assert.equal(entry.action, 'unlock');
  assert.equal(entry.old_value, true);
});

test('set_lock: NOT_FOUND, CONFLICT, INVALID_ARGUMENT', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.set_lock', { org: 'acme', key: 'nope', locked: true, actor: 'a' }), NOT_FOUND);
  assert.deepEqual(call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: true, actor: 'a', expected_revision: 1 }), CONFLICT);
  assert.deepEqual(call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: 'yes', actor: 'a' }), INVALID);
});
