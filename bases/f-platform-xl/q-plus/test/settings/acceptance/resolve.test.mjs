import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, seedDocumentation, INVALID, NOT_FOUND } from '../settings-harness.mjs';

function seeded() {
  const harness = createHarness();
  seedDocumentation(harness.call);
  harness.call('settings.set', { org: 'acme', key: 'booking.max_days', scope: 'site', scope_id: 'paris', value: 60, actor: 'bob' });
  harness.call('settings.set', { org: 'acme', key: 'booking.max_days', scope: 'user', scope_id: 'u7', value: 90, actor: 'bob' });
  return harness;
}

const query = { org: 'acme', key: 'booking.max_days', site: 'paris' };

test('resolve: user, then site, then default after lock (doc §7.8)', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.resolve', { ...query, user: 'u7' }),
    { ok: true, key: 'booking.max_days', type: 'int', value: 90, source: 'user', locked: false, revision: 3 });
  assert.deepEqual(call('settings.resolve', { ...query, user: 'u8' }),
    { ok: true, key: 'booking.max_days', type: 'int', value: 60, source: 'site', locked: false, revision: 3 });
  call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: true, actor: 'admin' });
  assert.deepEqual(call('settings.resolve', { ...query, user: 'u7' }),
    { ok: true, key: 'booking.max_days', type: 'int', value: 30, source: 'default', locked: true, revision: 4 });
});

test('resolve: org override wins over default, even when locked', () => {
  const { call } = seeded();
  call('settings.set', { org: 'acme', key: 'booking.max_days', scope: 'org', value: 20, actor: 'bob' });
  call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: true, actor: 'admin' });
  assert.equal(call('settings.resolve', { ...query, user: 'u7' }).source, 'org');
  call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: false, actor: 'admin' });
  assert.equal(call('settings.resolve', { ...query, user: 'u7' }).value, 90);
});

test('resolve: user is independent of site', () => {
  const { call } = seeded();
  assert.equal(call('settings.resolve', { org: 'acme', key: 'booking.max_days', user: 'u7' }).source, 'user');
  assert.equal(call('settings.resolve', { org: 'acme', key: 'booking.max_days' }).source, 'default');
});

test('resolve: NOT_FOUND and INVALID_ARGUMENT', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.resolve', { org: 'acme', key: 'nope' }), NOT_FOUND);
  assert.deepEqual(call('settings.resolve', { org: 'acme', key: 'booking.max_days', site: '' }), INVALID);
});

test('resolve_all: doc example', () => {
  const { call } = seeded();
  call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: true, actor: 'admin' });
  call('settings.set', { org: 'acme', key: 'mail.cc', scope: 'org', value: ['b@x.fr', 'A@x.fr'], actor: 'bob' });
  call('settings.unset', { org: 'acme', key: 'booking.max_days', scope: 'user', scope_id: 'u7', actor: 'admin' });
  call('settings.redefine', { org: 'acme', key: 'booking.max_days', type: 'int', default: 45, constraints: { min: 1, max: 60 }, actor: 'admin' });
  assert.deepEqual(call('settings.resolve_all', { org: 'acme', site: 'paris', user: 'u7' }), {
    ok: true, site: 'paris', user: 'u7',
    values: [
      { key: 'booking.max_days', value: 45, source: 'default' },
      { key: 'mail.cc', value: ['A@x.fr', 'b@x.fr'], source: 'org' },
      { key: 'ui.theme', value: 'light', source: 'default' },
    ],
  });
});

test('resolve_all: prefix, null echoes and INVALID_ARGUMENT', () => {
  const { call } = seeded();
  assert.deepEqual(call('settings.resolve_all', { org: 'acme', prefix: 'ui' }),
    { ok: true, site: null, user: null, values: [{ key: 'ui.theme', value: 'light', source: 'default' }] });
  assert.deepEqual(call('settings.resolve_all', { org: 'acme', user: null }), INVALID);
});
