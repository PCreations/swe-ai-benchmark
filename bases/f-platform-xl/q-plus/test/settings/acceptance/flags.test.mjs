import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, seedFlag, INVALID, NOT_FOUND, CONFLICT, FAILED, EXISTS, EXHAUSTED } from '../settings-harness.mjs';

test('define_flag: doc example (§7.11)', () => {
  const { call } = createHarness();
  assert.deepEqual(seedFlag(call), {
    ok: true, flag: 'new_checkout', description: '', enabled: true, rollout_bp: 2500, allow: ['u1', 'u2'], deny: ['u3'], sites: [],
    salt: 'new_checkout', version: 1, created_at: '2026-05-01T08:06:00Z', updated_at: '2026-05-01T08:06:00Z',
  });
});

test('define_flag: defaults and explicit salt', () => {
  const { call } = createHarness();
  const response = call('settings.define_flag', { org: 'acme', flag: 'dark_mode', salt: 'S1', actor: 'a' });
  assert.equal(response.enabled, false);
  assert.equal(response.rollout_bp, 0);
  assert.equal(response.salt, 'S1');
});

test('define_flag: INVALID_ARGUMENT, ALREADY_EXISTS, RESOURCE_EXHAUSTED', () => {
  const { call } = createHarness();
  seedFlag(call);
  const base = { org: 'acme', flag: 'other', actor: 'a' };
  for (const extra of [{ allow: ['u1'], deny: ['u1'] }, { rollout_bp: 10001 }, { allow: ['a', 'a'] }, { sites: [''] }, { enabled: 1 }, { salt: '_x' }, { flag: 'Bad' }]) {
    assert.deepEqual(call('settings.define_flag', { ...base, ...extra }), INVALID, JSON.stringify(extra));
  }
  assert.deepEqual(call('settings.define_flag', { ...base, flag: 'new_checkout' }), EXISTS);
  for (let index = 1; index < 100; index += 1) call('settings.define_flag', { ...base, flag: `f${index}` });
  assert.deepEqual(call('settings.define_flag', { ...base, flag: 'f100' }), EXHAUSTED);
});

test('update_flag: doc examples (§7.12)', () => {
  const { call } = createHarness();
  seedFlag(call);
  assert.deepEqual(call('settings.update_flag', { org: 'acme', flag: 'new_checkout', deny: ['u1'], actor: 'admin' }), FAILED);
  assert.deepEqual(call('settings.update_flag', { org: 'acme', flag: 'new_checkout', sites: ['paris'], rollout_bp: 10000, expected_version: 1, actor: 'admin' }, '2026-05-01T08:06:06Z'), {
    ok: true, flag: 'new_checkout', description: '', enabled: true, rollout_bp: 10000, allow: ['u1', 'u2'], deny: ['u3'], sites: ['paris'],
    salt: 'new_checkout', version: 2, created_at: '2026-05-01T08:06:00Z', updated_at: '2026-05-01T08:06:06Z', changed: true,
  });
});

test('update_flag: unchanged call and description-only change', () => {
  const { call } = createHarness();
  seedFlag(call);
  assert.equal(call('settings.update_flag', { org: 'acme', flag: 'new_checkout', allow: ['u2', 'u1'], actor: 'a' }).changed, false);
  const response = call('settings.update_flag', { org: 'acme', flag: 'new_checkout', description: 'Checkout', actor: 'a' });
  assert.equal(response.changed, true);
  assert.equal(response.version, 2);
  const [entry] = call('settings.history', { org: 'acme', limit: 1 }).entries;
  assert.equal(entry.action, 'flag_update');
  assert.deepEqual(entry.old_value, entry.new_value);
});

test('update_flag: INVALID_ARGUMENT, NOT_FOUND, CONFLICT', () => {
  const { call } = createHarness();
  seedFlag(call);
  assert.deepEqual(call('settings.update_flag', { org: 'acme', flag: 'new_checkout', allow: ['x'], deny: ['x'], actor: 'a' }), INVALID);
  assert.deepEqual(call('settings.update_flag', { org: 'acme', flag: 'new_checkout', salt: 'x', actor: 'a' }), INVALID);
  assert.deepEqual(call('settings.update_flag', { org: 'acme', flag: 'nope', actor: 'a' }), NOT_FOUND);
  assert.deepEqual(call('settings.update_flag', { org: 'acme', flag: 'new_checkout', expected_version: 3, actor: 'a' }), CONFLICT);
});

test('get_flag and list_flags', () => {
  const { call } = createHarness();
  seedFlag(call);
  call('settings.define_flag', { org: 'acme', flag: 'dark_mode', actor: 'a' });
  assert.equal(call('settings.get_flag', { org: 'acme', flag: 'dark_mode' }).salt, 'dark_mode');
  assert.deepEqual(call('settings.get_flag', { org: 'acme', flag: 'nope' }), NOT_FOUND);
  assert.deepEqual(call('settings.get_flag', { org: 'acme' }), INVALID);
  assert.deepEqual(call('settings.list_flags', { org: 'acme' }).items.map((f) => f.flag), ['dark_mode', 'new_checkout']);
  assert.deepEqual(call('settings.list_flags', { org: 'acme', prefix: 'new' }).items.map((f) => f.flag), ['new_checkout']);
  assert.deepEqual(call('settings.list_flags', { org: 'acme', prefix: 1 }), INVALID);
});

test('evaluate_flag: doc examples (§7.15)', () => {
  const { call } = createHarness();
  seedFlag(call);
  const evaluate = (subject, site) => call('settings.evaluate_flag', { org: 'acme', flag: 'new_checkout', subject, ...(site ? { site } : {}) });
  assert.deepEqual(evaluate('u1'), { ok: true, flag: 'new_checkout', subject: 'u1', enabled: true, reason: 'allow_list', bucket: 4302, version: 1 });
  assert.deepEqual(evaluate('u3'), { ok: true, flag: 'new_checkout', subject: 'u3', enabled: false, reason: 'deny_list', bucket: 9064, version: 1 });
  assert.deepEqual(evaluate('u4'), { ok: true, flag: 'new_checkout', subject: 'u4', enabled: true, reason: 'rollout', bucket: 2397, version: 1 });
  assert.deepEqual(evaluate('u5'), { ok: true, flag: 'new_checkout', subject: 'u5', enabled: false, reason: 'rollout', bucket: 4778, version: 1 });
  call('settings.update_flag', { org: 'acme', flag: 'new_checkout', sites: ['paris'], rollout_bp: 10000, expected_version: 1, actor: 'admin' });
  assert.deepEqual(evaluate('u5'), { ok: true, flag: 'new_checkout', subject: 'u5', enabled: false, reason: 'site_excluded', bucket: 4778, version: 2 });
  assert.deepEqual(evaluate('u5', 'paris'), { ok: true, flag: 'new_checkout', subject: 'u5', enabled: true, reason: 'rollout', bucket: 4778, version: 2 });
  call('settings.update_flag', { org: 'acme', flag: 'new_checkout', enabled: false, actor: 'admin' });
  assert.equal(evaluate('u1').reason, 'disabled');
});

test('evaluate_flag: NOT_FOUND and INVALID_ARGUMENT', () => {
  const { call } = createHarness();
  seedFlag(call);
  assert.deepEqual(call('settings.evaluate_flag', { org: 'acme', flag: 'nope', subject: 'u1' }), NOT_FOUND);
  assert.deepEqual(call('settings.evaluate_flag', { org: 'acme', flag: 'new_checkout' }), INVALID);
});
