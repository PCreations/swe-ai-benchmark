import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, seedDocumentation, INVALID } from '../settings-harness.mjs';

/** Replays the scenario of §7.10 with the documented instants. */
function documentedScenario() {
  const harness = createHarness();
  const { call } = harness;
  seedDocumentation(call);
  call('settings.set', { org: 'acme', key: 'booking.max_days', scope: 'site', scope_id: 'paris', value: 60, actor: 'bob' });
  call('settings.set', { org: 'acme', key: 'booking.max_days', scope: 'user', scope_id: 'u7', value: 90, actor: 'bob' });
  call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: true, actor: 'admin' }, '2026-05-01T08:03:00Z');
  call('settings.set', { org: 'acme', key: 'mail.cc', scope: 'org', value: ['b@x.fr', 'A@x.fr'], actor: 'bob' });
  call('settings.unset', { org: 'acme', key: 'booking.max_days', scope: 'user', scope_id: 'u7', actor: 'admin' }, '2026-05-01T08:04:01Z');
  call('settings.redefine', { org: 'acme', key: 'booking.max_days', type: 'int', default: 45, constraints: { min: 1, max: 60 }, actor: 'admin' }, '2026-05-01T08:04:03Z');
  return harness;
}

test('history: doc example, newest first with next_cursor', () => {
  const { call } = documentedScenario();
  assert.deepEqual(call('settings.history', { org: 'acme', key: 'booking.max_days', limit: 3 }), {
    ok: true,
    entries: [
      { seq: 9, at: '2026-05-01T08:04:03Z', kind: 'setting', key: 'booking.max_days', action: 'redefine', scope: 'org', scope_id: null,
        old_value: { type: 'int', default: 30, constraints: { min: 1, max: 365 }, scopes: ['org', 'site', 'user'] },
        new_value: { type: 'int', default: 45, constraints: { min: 1, max: 60 }, scopes: ['org', 'site', 'user'] }, actor: 'admin', revision: 6 },
      { seq: 8, at: '2026-05-01T08:04:01Z', kind: 'setting', key: 'booking.max_days', action: 'unset', scope: 'user', scope_id: 'u7',
        old_value: 90, new_value: null, actor: 'admin', revision: 5 },
      { seq: 6, at: '2026-05-01T08:03:00Z', kind: 'setting', key: 'booking.max_days', action: 'lock', scope: 'org', scope_id: null,
        old_value: false, new_value: true, actor: 'admin', revision: 4 },
    ],
    next_cursor: '6',
  });
});

test('history: cursor continues strictly before the given seq', () => {
  const { call } = documentedScenario();
  const page = call('settings.history', { org: 'acme', key: 'booking.max_days', cursor: '6' });
  assert.deepEqual(page.entries.map((entry) => entry.seq), [5, 4, 1]);
  assert.equal(page.next_cursor, null);
  assert.deepEqual(page.entries.map((entry) => entry.action), ['set', 'set', 'define']);
  assert.equal(page.entries[2].old_value, null);
});

test('history: filters by kind, scope, scope_id and actor', () => {
  const { call } = documentedScenario();
  call('settings.define_flag', { org: 'acme', flag: 'f', actor: 'ops' });
  assert.deepEqual(call('settings.history', { org: 'acme', kind: 'flag' }).entries.map((e) => e.action), ['flag_define']);
  assert.deepEqual(call('settings.history', { org: 'acme', scope_id: 'u7' }).entries.map((e) => e.seq), [8, 5]);
  assert.deepEqual(call('settings.history', { org: 'acme', scope: 'site' }).entries.map((e) => e.seq), [4]);
  assert.deepEqual(call('settings.history', { org: 'acme', actor: 'bob', kind: 'setting' }).entries.map((e) => e.seq), [7, 5, 4]);
  assert.deepEqual(call('settings.history', { org: 'nobody' }), { ok: true, entries: [], next_cursor: null });
});

test('history: INVALID_ARGUMENT', () => {
  const { call } = documentedScenario();
  for (const args of [{ cursor: 'x' }, { cursor: '1234567890' }, { cursor: 6 }, { kind: 'other' }, { limit: 0 }, { scope: 'team' }]) {
    assert.deepEqual(call('settings.history', { org: 'acme', ...args }), INVALID, JSON.stringify(args));
  }
});
