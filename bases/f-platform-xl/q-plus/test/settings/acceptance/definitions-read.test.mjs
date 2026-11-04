import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, seedDocumentation, INVALID, NOT_FOUND } from '../settings-harness.mjs';

test('get_definition: returns the definition view', () => {
  const { call } = createHarness();
  seedDocumentation(call);
  const response = call('settings.get_definition', { org: 'acme', key: 'booking.max_days' });
  assert.equal(response.ok, true);
  assert.equal(response.key, 'booking.max_days');
  assert.equal(response.created_at, '2026-05-01T08:00:00Z');
  assert.deepEqual(Object.keys(response), ['ok', 'key', 'type', 'description', 'default', 'constraints', 'scopes', 'locked', 'revision', 'created_at', 'updated_at']);
});

test('get_definition: NOT_FOUND, also across organisations', () => {
  const { call } = createHarness();
  seedDocumentation(call);
  assert.deepEqual(call('settings.get_definition', { org: 'acme', key: 'nope' }), NOT_FOUND);
  assert.deepEqual(call('settings.get_definition', { org: 'other', key: 'ui.theme' }), NOT_FOUND);
});

test('get_definition: INVALID_ARGUMENT', () => {
  const { call } = createHarness();
  assert.deepEqual(call('settings.get_definition', { org: 'acme' }), INVALID);
  assert.deepEqual(call('settings.get_definition', { org: 'acme', key: 'x', more: 1 }), INVALID);
});

test('list_definitions: first page of two with next_cursor (doc §7.4)', () => {
  const { call } = createHarness();
  seedDocumentation(call);
  const first = call('settings.list_definitions', { org: 'acme', limit: 2 });
  assert.deepEqual(first.items.map((item) => item.key), ['booking.max_days', 'mail.cc']);
  assert.equal(first.next_cursor, 'mail.cc');
  const second = call('settings.list_definitions', { org: 'acme', limit: 2, cursor: first.next_cursor });
  assert.deepEqual(second.items.map((item) => item.key), ['ui.theme']);
  assert.equal(second.next_cursor, null);
});

test('list_definitions: prefix and non-existing cursor', () => {
  const { call } = createHarness();
  seedDocumentation(call);
  assert.deepEqual(call('settings.list_definitions', { org: 'acme', prefix: 'ui.' }).items.map((i) => i.key), ['ui.theme']);
  assert.deepEqual(call('settings.list_definitions', { org: 'acme', cursor: 'c' }).items.map((i) => i.key), ['mail.cc', 'ui.theme']);
  assert.deepEqual(call('settings.list_definitions', { org: 'empty' }), { ok: true, items: [], next_cursor: null });
});

test('list_definitions: exact page size gives a null cursor', () => {
  const { call } = createHarness();
  seedDocumentation(call);
  assert.equal(call('settings.list_definitions', { org: 'acme', limit: 3 }).next_cursor, null);
});

test('list_definitions: INVALID_ARGUMENT', () => {
  const { call } = createHarness();
  assert.deepEqual(call('settings.list_definitions', { org: 'acme', limit: 0 }), INVALID);
  assert.deepEqual(call('settings.list_definitions', { org: 'acme', limit: 101 }), INVALID);
  assert.deepEqual(call('settings.list_definitions', { org: 'acme', cursor: 'Bad' }), INVALID);
  assert.deepEqual(call('settings.list_definitions', { org: 'acme', prefix: 'x'.repeat(65) }), INVALID);
});
