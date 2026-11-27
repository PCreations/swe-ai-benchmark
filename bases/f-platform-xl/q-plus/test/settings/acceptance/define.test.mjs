import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, seedDocumentation, INVALID, EXISTS, EXHAUSTED } from '../settings-harness.mjs';

const base = { org: 'acme', key: 'a.b', type: 'int', default: 1, actor: 'admin' };

test('define: int with constraints (doc §7.1)', () => {
  const { call } = createHarness();
  const response = call('settings.define', { org: 'acme', key: 'booking.max_days', type: 'int', default: 30, constraints: { min: 1, max: 365 }, description: 'Horizon', actor: 'admin' }, '2026-05-01T08:00:00Z');
  assert.deepEqual(response, {
    ok: true, key: 'booking.max_days', type: 'int', description: 'Horizon', default: 30, constraints: { min: 1, max: 365 },
    scopes: ['org', 'site', 'user'], locked: false, revision: 1, created_at: '2026-05-01T08:00:00Z', updated_at: '2026-05-01T08:00:00Z',
  });
});

test('define: enum scopes are returned in canonical order', () => {
  const { call } = createHarness();
  const response = call('settings.define', { org: 'acme', key: 'ui.theme', type: 'enum', default: 'light', constraints: { values: ['light', 'dark', 'auto'] }, scopes: ['user', 'org'], actor: 'admin' });
  assert.deepEqual(response.scopes, ['org', 'user']);
  assert.deepEqual(response.constraints, { values: ['light', 'dark', 'auto'] });
  assert.equal(response.description, '');
});

test('define: string_list default is sorted and constraints defaulted', () => {
  const { call } = createHarness();
  const response = call('settings.define', { org: 'acme', key: 'mail.cc', type: 'string_list', default: ['z@x.fr', 'a@x.fr'], actor: 'admin' });
  assert.deepEqual(response.default, ['a@x.fr', 'z@x.fr']);
  assert.deepEqual(response.constraints, { max_items: 20, max_item_len: 64 });
});

test('define: normalised constraints of every type', () => {
  const { call } = createHarness();
  assert.deepEqual(call('settings.define', { ...base, key: 'i.x' }).constraints, { min: null, max: null });
  assert.deepEqual(call('settings.define', { ...base, key: 'b.x', type: 'bool', default: true }).constraints, {});
  assert.deepEqual(call('settings.define', { ...base, key: 's.x', type: 'string', default: 'x' }).constraints, { min_len: 0, max_len: 256 });
});

test('define: description and string values are NFC normalised', () => {
  const { call } = createHarness();
  const response = call('settings.define', { ...base, type: 'string', default: 'é', description: 'Café' });
  assert.equal(response.default, 'é');
  assert.equal(response.description, 'Café');
});

test('define: INVALID_ARGUMENT when the default violates the constraints (doc)', () => {
  const { call } = createHarness();
  assert.deepEqual(call('settings.define', { org: 'acme', key: 'x.y', type: 'int', default: 0, constraints: { min: 1 }, actor: 'admin' }), INVALID);
});

test('define: INVALID_ARGUMENT for malformed shapes', () => {
  const { call } = createHarness();
  const cases = [
    null, [], { ...base, extra: 1 }, { ...base, org: undefined }, { ...base, description: null },
    { ...base, key: 'Bad' }, { ...base, key: 'a.b.c.d.e' }, { ...base, type: 'float' },
    { ...base, default: 1.5 }, { ...base, default: null }, { ...base, default: { a: 1 } },
    { ...base, default: [1] }, { ...base, scopes: [] }, { ...base, scopes: ['org', 'org'] },
    { ...base, scopes: ['team'] }, { ...base, description: 'x'.repeat(201) }, { ...base, constraints: [] },
    { ...base, default: 2 ** 53 }, { ...base, actor: '-bad' },
  ];
  for (const args of cases) {
    const payload = args && Object.fromEntries(Object.entries(args).filter(([, v]) => v !== undefined));
    assert.deepEqual(call('settings.define', Array.isArray(args) ? args : payload), INVALID, JSON.stringify(args));
  }
});

test('define: INVALID_ARGUMENT for constraints invalid for the type', () => {
  const { call } = createHarness();
  const cases = [
    { type: 'bool', default: true, constraints: { min: 1 } },
    { type: 'int', default: 1, constraints: { min: 5, max: 1 } },
    { type: 'int', default: 1, constraints: { min: 1.5 } },
    { type: 'string', default: '', constraints: { max_len: 4097 } },
    { type: 'string', default: '', constraints: { min_len: 3, max_len: 2 } },
    { type: 'enum', default: 'a', constraints: {} },
    { type: 'enum', default: 'a', constraints: { values: [] } },
    { type: 'enum', default: 'a', constraints: { values: ['a', 'a'] } },
    { type: 'enum', default: 'a', constraints: { values: ['A'] } },
    { type: 'string_list', default: [], constraints: { max_items: 101 } },
    { type: 'string_list', default: [], constraints: { max_item_len: 0 } },
  ];
  for (const variant of cases) {
    assert.deepEqual(call('settings.define', { ...base, ...variant }), INVALID, JSON.stringify(variant));
  }
});

test('define: INVALID_ARGUMENT when the default does not have the type', () => {
  const { call } = createHarness();
  assert.deepEqual(call('settings.define', { ...base, type: 'bool', default: 1 }), INVALID);
  assert.deepEqual(call('settings.define', { ...base, type: 'string_list', default: 'a' }), INVALID);
  assert.deepEqual(call('settings.define', { ...base, type: 'enum', default: 'z', constraints: { values: ['a'] } }), INVALID);
  assert.deepEqual(call('settings.define', { ...base, type: 'string_list', default: ['a', 'a'] }), INVALID);
});

test('define: ALREADY_EXISTS for a key already defined', () => {
  const { call } = createHarness();
  seedDocumentation(call);
  assert.deepEqual(call('settings.define', { ...base, key: 'ui.theme' }), EXISTS);
});

test('define: RESOURCE_EXHAUSTED beyond 200 definitions', () => {
  const { call } = createHarness();
  for (let index = 0; index < 200; index += 1) {
    assert.equal(call('settings.define', { ...base, key: `k${index}` }).ok, true);
  }
  assert.deepEqual(call('settings.define', { ...base, key: 'k200' }), EXHAUSTED);
  assert.deepEqual(call('settings.define', { ...base, key: 'k0' }), EXISTS);
  assert.equal(call('settings.define', { ...base, org: 'other', key: 'k200' }).ok, true);
});
