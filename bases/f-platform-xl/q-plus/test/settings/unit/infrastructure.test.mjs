import { test } from 'node:test';
import assert from 'node:assert/strict';
import { compareCodePoints, codePointCount, sortByCodePoints } from '../../../src/modules/settings/shared/unicode-text.mjs';
import { jsonEquals, cloneJson } from '../../../src/modules/settings/shared/json-value.mjs';
import { decodeSettingsState, encodeSettingsState } from '../../../src/modules/settings/infrastructure/state-codec.mjs';
import { runOperation } from '../../../src/modules/settings/application/operation-runner.mjs';
import { SettingsError, isSettingsError, conflict } from '../../../src/modules/settings/errors/settings-error.mjs';
import { paginateByKey } from '../../../src/modules/settings/application/keyset-pagination.mjs';
import { assertShape } from '../../../src/modules/settings/validation/shape-validator.mjs';
import { requiredField, optionalField } from '../../../src/modules/settings/validation/field-rules.mjs';
import { isRawValue } from '../../../src/modules/settings/validation/raw-value.mjs';
import { isPlainObject } from '../../../src/modules/settings/validation/primitives.mjs';

test('code point comparison (§2.3 example)', () => {
  assert.deepEqual(sortByCodePoints(['é', 'a', 'Z', 'A@x.fr']), ['A@x.fr', 'Z', 'a', 'é']);
  assert.ok(compareCodePoints('\u{1F600}', '￿') > 0);
  assert.equal(compareCodePoints('ab', 'ab'), 0);
  assert.ok(compareCodePoints('a', 'ab') < 0);
  assert.equal(codePointCount('a\u{1F600}'), 2);
});

test('JSON equality is structural and typed', () => {
  assert.equal(jsonEquals([1, 'a'], [1, 'a']), true);
  assert.equal(jsonEquals([1], ['1']), false);
  assert.equal(jsonEquals({ a: [1] }, { a: [1] }), true);
  assert.equal(jsonEquals({ a: 1 }, { b: 1 }), false);
  assert.equal(jsonEquals({ a: 1 }, { a: 1, b: 2 }), false);
  assert.equal(jsonEquals([1], { 0: 1 }), false);
  assert.equal(jsonEquals(null, {}), false);
  assert.equal(cloneJson(undefined), undefined);
});

test('state codec round-trips and tolerates a missing snapshot', () => {
  assert.equal(decodeSettingsState(undefined).size, 0);
  assert.equal(decodeSettingsState(null).size, 0);
  assert.equal(decodeSettingsState({ format: 1 }).size, 0);
  assert.deepEqual(encodeSettingsState(new Map()), { format: 1, organisations: [] });
});

test('operation runner maps business errors and rethrows the others', () => {
  assert.deepEqual(runOperation(() => { throw conflict('x'); }), { ok: false, error: 'CONFLICT' });
  assert.throws(() => runOperation(() => { throw new RangeError('bug'); }), RangeError);
  assert.equal(isSettingsError(new SettingsError('NOPE')), false);
  assert.equal(new SettingsError('CONFLICT').message, 'CONFLICT');
});

test('keyset pagination', () => {
  assert.deepEqual(paginateByKey(['a', 'b', 'c'], 2, (x) => x), { page: ['a', 'b'], nextCursor: 'b' });
  assert.deepEqual(paginateByKey(['a'], undefined, (x) => x), { page: ['a'], nextCursor: null });
});

test('shape validator: unknown, missing, null, rule', () => {
  const schema = { a: requiredField((v) => v === 1), b: optionalField(() => true) };
  assert.deepEqual(assertShape({ a: 1 }, schema), { a: 1 });
  for (const args of [{ a: 1, c: 1 }, {}, { a: null }, { a: 2 }, { a: 1, b: null }, 'x']) {
    assert.throws(() => assertShape(args, schema), (error) => error.code === 'INVALID_ARGUMENT');
  }
});

test('raw values and plain objects', () => {
  assert.equal(isRawValue('x'.repeat(4096)), true);
  assert.equal(isRawValue('x'.repeat(4097)), false);
  assert.equal(isRawValue(new Array(101).fill('a')), false);
  assert.equal(isRawValue(1.5), false);
  assert.equal(isPlainObject(Object.create(null)), true);
  assert.equal(isPlainObject(new Map()), false);
});
