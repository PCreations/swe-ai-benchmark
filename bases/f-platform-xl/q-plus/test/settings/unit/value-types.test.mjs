import { test } from 'node:test';
import assert from 'node:assert/strict';
import { normalizeConstraintsFor, normalizeValueFor, valueSatisfies, confrontValue } from '../../../src/modules/settings/domain/value-types/typed-values.mjs';
import { valueTypeNamed, TYPE_NAMES } from '../../../src/modules/settings/domain/value-types/type-registry.mjs';

test('registry knows the five documented types', () => {
  assert.deepEqual(TYPE_NAMES, ['bool', 'int', 'string', 'enum', 'string_list']);
  assert.throws(() => valueTypeNamed('float'), TypeError);
});

test('int constraints: optional bounds become null', () => {
  assert.deepEqual(normalizeConstraintsFor('int', undefined), { min: null, max: null });
  assert.deepEqual(normalizeConstraintsFor('int', { max: 3 }), { min: null, max: 3 });
  assert.equal(normalizeConstraintsFor('int', { min: 3, max: 2 }), undefined);
  assert.equal(normalizeConstraintsFor('int', { step: 1 }), undefined);
  assert.equal(valueSatisfies('int', 5, { min: null, max: 4 }), false);
  assert.equal(valueSatisfies('int', -5, { min: null, max: null }), true);
});

test('string constraints and code point lengths', () => {
  assert.deepEqual(normalizeConstraintsFor('string', { min_len: 1 }), { min_len: 1, max_len: 256 });
  assert.equal(valueSatisfies('string', '\u{1F600}', { min_len: 1, max_len: 1 }), true);
  assert.equal(valueSatisfies('string', '', { min_len: 1, max_len: 1 }), false);
  assert.equal(normalizeValueFor('string', 1), undefined);
});

test('enum: exact and case sensitive', () => {
  const constraints = normalizeConstraintsFor('enum', { values: ['a', 'b'] });
  assert.equal(valueSatisfies('enum', 'A', constraints), false);
  assert.equal(valueSatisfies('enum', 'a', constraints), true);
  assert.equal(normalizeConstraintsFor('enum', { values: new Array(51).fill(0).map((_, i) => `v${i}`) }), undefined);
});

test('string_list: NFC then code point sort (§3.3 examples)', () => {
  assert.deepEqual(normalizeValueFor('string_list', ['z@x.fr', 'a@x.fr']), ['a@x.fr', 'z@x.fr']);
  assert.deepEqual(normalizeValueFor('string_list', ['b', 'B']), ['B', 'b']);
  assert.deepEqual(normalizeValueFor('string_list', ['é', 'a', 'Z']), ['Z', 'a', 'é']);
  assert.equal(normalizeValueFor('string_list', [1]), undefined);
  const constraints = { max_items: 1, max_item_len: 2 };
  assert.equal(valueSatisfies('string_list', ['a', 'b'], constraints), false);
  assert.equal(valueSatisfies('string_list', ['abc'], constraints), false);
});

test('bool accepts only booleans and has no constraint', () => {
  assert.deepEqual(confrontValue('bool', true, {}), { matchesType: true, satisfies: true, value: true });
  assert.equal(confrontValue('bool', 0, {}).matchesType, false);
  assert.equal(normalizeConstraintsFor('bool', { x: 1 }), undefined);
});
