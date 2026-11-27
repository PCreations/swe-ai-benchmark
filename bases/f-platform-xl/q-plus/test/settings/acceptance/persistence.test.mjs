import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, reload, seedDocumentation, seedFlag } from '../settings-harness.mjs';

test('persistence: a reloaded module behaves like the original', () => {
  const original = createHarness();
  seedDocumentation(original.call);
  seedFlag(original.call);
  original.call('settings.set', { org: 'acme', key: 'booking.max_days', scope: 'site', scope_id: 'paris', value: 60, actor: 'bob' });
  original.call('settings.set', { org: 'acme', key: 'booking.max_days', scope: 'org', value: 40, actor: 'bob' });
  original.call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: true, actor: 'admin' });
  const copy = reload(original);
  for (const [op, args] of [
    ['settings.resolve_all', { org: 'acme', site: 'paris' }],
    ['settings.history', { org: 'acme', limit: 100 }],
    ['settings.list_flags', { org: 'acme' }],
    ['settings.list_definitions', { org: 'acme' }],
  ]) {
    assert.deepEqual(copy.call(op, args), original.call(op, args));
  }
  copy.call('settings.set_lock', { org: 'acme', key: 'booking.max_days', locked: false, actor: 'admin' });
  assert.equal(copy.call('settings.resolve', { org: 'acme', key: 'booking.max_days', site: 'paris' }).value, 60);
  const next = copy.call('settings.define', { org: 'acme', key: 'z.z', type: 'bool', default: true, actor: 'a' });
  assert.equal(next.ok, true);
  assert.equal(copy.call('settings.history', { org: 'acme', limit: 1 }).entries[0].seq, 9);
});

test('persistence: reads and errors never mark the state dirty', () => {
  const harness = createHarness();
  seedDocumentation(harness.call);
  const before = harness.dirtyCount();
  harness.call('settings.get_definition', { org: 'acme', key: 'ui.theme' });
  harness.call('settings.define', { org: 'new', key: 'x', type: 'int', default: 'bad', actor: 'a' });
  harness.call('settings.set_lock', { org: 'acme', key: 'ui.theme', locked: false, actor: 'a' });
  assert.equal(harness.dirtyCount(), before);
  assert.equal(harness.module.snapshot().organisations.length, 1);
});

test('module contract: id, one handler per operation, read api', () => {
  const { module, call } = createHarness();
  assert.equal(module.id, 'settings');
  assert.equal(Object.keys(module.handlers).length, 15);
  seedDocumentation(call);
  assert.equal(module.api.resolve({ org: 'acme', key: 'ui.theme' }).value, 'light');
  assert.equal(module.api.getDefinition({ org: 'acme', key: 'mail.cc' }).type, 'string_list');
  assert.deepEqual(module.api.listFlags({ org: 'acme' }), { ok: true, items: [] });
  assert.equal(module.api.listDefinitions({ org: 'acme' }).items.length, 3);
  assert.equal(module.api.resolveAll({ org: 'acme' }).values.length, 3);
  assert.equal(module.api.getFlag({ org: 'acme', flag: 'x' }).error, 'NOT_FOUND');
  assert.equal(module.api.evaluateFlag({ org: 'acme', flag: 'x', subject: 'u' }).error, 'NOT_FOUND');
});
