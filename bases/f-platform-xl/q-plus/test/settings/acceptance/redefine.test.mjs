import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, seedDocumentation, INVALID, NOT_FOUND, CONFLICT, FAILED } from '../settings-harness.mjs';

function seeded() {
  const harness = createHarness();
  seedDocumentation(harness.call);
  harness.call('settings.set', { org: 'acme', key: 'booking.max_days', scope: 'site', scope_id: 'paris', value: 60, actor: 'bob' });
  harness.call('settings.set', { org: 'acme', key: 'booking.max_days', scope: 'user', scope_id: 'u7', value: 90, actor: 'bob' });
  return harness;
}

const redefine = { org: 'acme', key: 'booking.max_days', type: 'int', actor: 'admin' };

test('redefine: FAILED_PRECONDITION when overrides exceed new constraints (doc §7.2)', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.redefine', { ...redefine, constraints: { min: 1, max: 50 } }), FAILED);
  assert.equal(call('settings.get_definition', { org: 'acme', key: 'booking.max_days' }).revision, 3);
});

test('redefine: effective change bumps revision and records history', () => {
  const { call } = seeded();
  const response = call('settings.redefine', { ...redefine, default: 45, constraints: { min: 1, max: 100 } }, '2026-05-01T09:00:00Z');
  assert.equal(response.ok, true);
  assert.equal(response.changed, true);
  assert.equal(response.revision, 4);
  assert.equal(response.default, 45);
  assert.equal(response.updated_at, '2026-05-01T09:00:00Z');
  const [entry] = call('settings.history', { org: 'acme', limit: 1 }).entries;
  assert.equal(entry.action, 'redefine');
  assert.deepEqual(entry.new_value.constraints, { min: 1, max: 100 });
});

test('redefine: no effective change answers changed false without history', () => {
  const { call } = seeded();
  const before = call('settings.history', { org: 'acme' }).entries.length;
  const response = call('settings.redefine', { ...redefine, default: 30, scopes: ['user', 'site', 'org'], description: 'Horizon' });
  assert.equal(response.changed, false);
  assert.equal(response.revision, 3);
  assert.equal(call('settings.history', { org: 'acme' }).entries.length, before);
});

test('redefine: description-only change is effective with equal summaries', () => {
  const { call } = seeded();
  const response = call('settings.redefine', { ...redefine, description: 'New' });
  assert.equal(response.changed, true);
  const [entry] = call('settings.history', { org: 'acme', limit: 1 }).entries;
  assert.deepEqual(entry.old_value, entry.new_value);
});

test('redefine: FAILED_PRECONDITION when the default violates kept constraints', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.redefine', { ...redefine, default: 400 }), FAILED);
});

test('redefine: FAILED_PRECONDITION when an override is at a removed scope (even locked)', () => {
  const { call } = seeded();
  call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: true, actor: 'admin' });
  assert.deepEqual(call('settings.redefine', { ...redefine, scopes: ['org', 'site'] }), FAILED);
  call('settings.unset', { org: 'acme', key: 'booking.max_days', scope: 'user', scope_id: 'u7', actor: 'admin' });
  const response = call('settings.redefine', { ...redefine, scopes: ['site', 'org'] });
  assert.deepEqual(response.scopes, ['org', 'site']);
  assert.equal(response.locked, true);
});

test('redefine: FAILED_PRECONDITION when the type differs', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.redefine', { ...redefine, type: 'string' }), FAILED);
});

test('redefine: CONFLICT on expected_revision, checked before the type', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.redefine', { ...redefine, type: 'string', expected_revision: 1 }), CONFLICT);
  assert.equal(call('settings.redefine', { ...redefine, description: 'x', expected_revision: 3 }).revision, 4);
});

test('redefine: NOT_FOUND for an unknown key', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.redefine', { ...redefine, key: 'nope' }), NOT_FOUND);
});

test('redefine: INVALID_ARGUMENT for argument-level errors', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.redefine', { ...redefine, type: undefined }), INVALID);
  assert.deepEqual(call('settings.redefine', { org: 'acme', key: 'booking.max_days', actor: 'admin' }), INVALID);
  assert.deepEqual(call('settings.redefine', { ...redefine, constraints: { min: 'a' } }), INVALID);
  assert.deepEqual(call('settings.redefine', { ...redefine, default: 'x' }), INVALID);
  assert.deepEqual(call('settings.redefine', { ...redefine, default: 0, constraints: { min: 1 } }), INVALID);
  assert.deepEqual(call('settings.redefine', { ...redefine, key: 'nope', default: 'x' }), INVALID);
  assert.deepEqual(call('settings.redefine', { ...redefine, expected_revision: -1 }), INVALID);
});
