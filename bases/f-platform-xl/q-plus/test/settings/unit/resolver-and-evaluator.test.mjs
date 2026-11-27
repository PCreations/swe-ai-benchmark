import { test } from 'node:test';
import assert from 'node:assert/strict';
import { resolveSetting } from '../../../src/modules/settings/domain/definitions/resolver.mjs';
import { emptyOverrideSlots, writeOverride, listOverrides, readOverride } from '../../../src/modules/settings/domain/definitions/override-slots.mjs';
import { evaluateFlagRules } from '../../../src/modules/settings/domain/flags/flag-evaluator.mjs';
import { createFlag, listsAreDisjoint, applyFlagChanges } from '../../../src/modules/settings/domain/flags/flag.mjs';

const definition = { key: 'k', default: 1, locked: false };

test('override slots are copied on write', () => {
  const empty = emptyOverrideSlots();
  const one = writeOverride(empty, 'site', 's1', 5);
  assert.equal(readOverride(empty, 'site', 's1'), undefined);
  assert.equal(readOverride(one, 'site', 's1'), 5);
  const two = writeOverride(writeOverride(one, 'org', null, 2), 'user', 'u', 9);
  assert.deepEqual(listOverrides(two), [
    { scope: 'org', scope_id: null, value: 2 },
    { scope: 'site', scope_id: 's1', value: 5 },
    { scope: 'user', scope_id: 'u', value: 9 },
  ]);
  assert.equal(readOverride(writeOverride(two, 'user', 'u', undefined), 'user', 'u'), undefined);
});

test('resolver walks user, site, org, default', () => {
  let slots = emptyOverrideSlots();
  assert.deepEqual(resolveSetting(definition, slots, {}), { value: 1, source: 'default' });
  slots = writeOverride(slots, 'org', null, 2);
  assert.deepEqual(resolveSetting(definition, slots, { site: 's' }), { value: 2, source: 'org' });
  slots = writeOverride(slots, 'site', 's', 3);
  assert.deepEqual(resolveSetting(definition, slots, { site: 's', user: 'u' }), { value: 3, source: 'site' });
  slots = writeOverride(slots, 'user', 'u', 4);
  assert.deepEqual(resolveSetting(definition, slots, { site: 's', user: 'u' }), { value: 4, source: 'user' });
  assert.deepEqual(resolveSetting({ ...definition, locked: true }, slots, { site: 's', user: 'u' }), { value: 2, source: 'org' });
});

test('flag evaluator applies the rules in order and always computes the bucket', () => {
  const flag = createFlag({ flag: 'dark_mode', at: 't', enabled: true, rollout_bp: 6000, deny: ['alice'], allow: ['alice', 'Bob'], sites: ['s1'] });
  assert.deepEqual(evaluateFlagRules(flag, 'alice', undefined), { enabled: false, reason: 'deny_list', bucket: 6063 });
  assert.deepEqual(evaluateFlagRules(flag, 'Bob', undefined), { enabled: true, reason: 'allow_list', bucket: 5948 });
  assert.equal(evaluateFlagRules(flag, 'carol', 's2').reason, 'site_excluded');
  assert.equal(evaluateFlagRules({ ...flag, enabled: false }, 'Bob', 's1').reason, 'disabled');
});

test('rollout is monotonic in rollout_bp', () => {
  const flag = createFlag({ flag: 'dark_mode', at: 't', enabled: true });
  const subjects = ['alice', 'Bob', 'u1', 'u2', 'u3'];
  let previous = new Set();
  for (const rollout of [0, 2500, 6000, 6064, 10000]) {
    const current = new Set(subjects.filter((s) => evaluateFlagRules({ ...flag, rollout_bp: rollout }, s).enabled));
    for (const subject of previous) assert.ok(current.has(subject));
    previous = current;
  }
  assert.equal(previous.size, subjects.length);
});

test('flag lists: sorted on change, disjointness', () => {
  const flag = createFlag({ flag: 'f', at: 't' });
  assert.deepEqual(applyFlagChanges(flag, { sites: ['b', 'A'] }).sites, ['A', 'b']);
  assert.equal(listsAreDisjoint(['a'], ['b']), true);
  assert.equal(listsAreDisjoint(['a'], ['a']), false);
});
