import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, seedDocumentation, INVALID, NOT_FOUND, CONFLICT, FAILED, OUT_OF_RANGE } from '../settings-harness.mjs';

const user = { org: 'acme', key: 'booking.max_days', scope: 'user', scope_id: 'u7', actor: 'bob' };

function seeded() {
  const harness = createHarness();
  seedDocumentation(harness.call);
  harness.call('settings.set', { org: 'acme', key: 'booking.max_days', scope: 'site', scope_id: 'paris', value: 60, actor: 'bob' });
  return harness;
}

test('set: doc sequence on booking.max_days (§7.5)', () => {
  const { call } = createHarness();
  seedDocumentation(call);
  assert.deepEqual(call('settings.set', { org: 'acme', key: 'booking.max_days', scope: 'site', scope_id: 'paris', value: 60, actor: 'bob' }),
    { ok: true, key: 'booking.max_days', scope: 'site', scope_id: 'paris', value: 60, revision: 2, changed: true });
  assert.deepEqual(call('settings.set', { ...user, value: 90, expected_revision: 2 }),
    { ok: true, key: 'booking.max_days', scope: 'user', scope_id: 'u7', value: 90, revision: 3, changed: true });
});

test('set: OUT_OF_RANGE when the value violates the constraints', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.set', { ...user, value: 900 }), OUT_OF_RANGE);
});

test('set: FAILED_PRECONDITION when the value does not have the type', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.set', { ...user, value: '90' }), FAILED);
});

test('set: CONFLICT on a stale expected_revision', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.set', { ...user, value: 90, expected_revision: 1 }), CONFLICT);
});

test('set: FAILED_PRECONDITION when the scope is not allowed', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.set', { org: 'acme', key: 'ui.theme', scope: 'site', scope_id: 'paris', value: 'dark', actor: 'bob' }), FAILED);
});

test('set: INVALID_ARGUMENT for scope_id presence rules', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.set', { org: 'acme', key: 'ui.theme', scope: 'org', scope_id: 'x', value: 'dark', actor: 'bob' }), INVALID);
  assert.deepEqual(call('settings.set', { org: 'acme', key: 'ui.theme', scope: 'user', value: 'dark', actor: 'bob' }), INVALID);
  assert.deepEqual(call('settings.set', { ...user, value: null }), INVALID);
  assert.deepEqual(call('settings.set', { ...user }), INVALID);
});

test('set: string_list value normalised; same value is not a change (doc)', () => {
  const { call } = seeded();
  const args = { org: 'acme', key: 'mail.cc', scope: 'org', actor: 'bob' };
  assert.deepEqual(call('settings.set', { ...args, value: ['b@x.fr', 'A@x.fr'] }),
    { ok: true, key: 'mail.cc', scope: 'org', scope_id: null, value: ['A@x.fr', 'b@x.fr'], revision: 2, changed: true });
  assert.deepEqual(call('settings.set', { ...args, value: ['A@x.fr', 'b@x.fr'] }),
    { ok: true, key: 'mail.cc', scope: 'org', scope_id: null, value: ['A@x.fr', 'b@x.fr'], revision: 2, changed: false });
});

test('set: locked setting refuses site and user but accepts org', () => {
  const { call } = seeded();
  call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: true, actor: 'admin' });
  assert.deepEqual(call('settings.set', { ...user, value: 10 }), FAILED);
  const response = call('settings.set', { org: 'acme', key: 'booking.max_days', scope: 'org', value: 10, actor: 'bob' });
  assert.equal(response.changed, true);
});

test('set: lock refusal comes before CONFLICT and type checks', () => {
  const { call } = seeded();
  call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: true, actor: 'admin' });
  assert.deepEqual(call('settings.set', { ...user, value: 'x', expected_revision: 0 }), FAILED);
});

test('set: NOT_FOUND for an unknown key', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.set', { ...user, key: 'nope', value: 1 }), NOT_FOUND);
});

test('set: string_list duplicate after NFC is OUT_OF_RANGE', () => {
  const { call } = seeded();
  const args = { org: 'acme', key: 'mail.cc', scope: 'org', actor: 'bob' };
  assert.deepEqual(call('settings.set', { ...args, value: ['é', 'é'] }), OUT_OF_RANGE);
  assert.deepEqual(call('settings.set', { ...args, value: [''] }), OUT_OF_RANGE);
});
