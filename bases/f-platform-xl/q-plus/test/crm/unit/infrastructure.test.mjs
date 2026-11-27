import { test } from 'node:test';
import assert from 'node:assert/strict';
import { argSchema, defaultedArg, optionalArg, parseArgs, requiredArg } from '../../../src/modules/crm/validation/arg-schema.mjs';
import { integerField, listField, nullableField, stringField, textField } from '../../../src/modules/crm/validation/field-types.mjs';
import { paginateSorted } from '../../../src/modules/crm/pagination/paginate.mjs';
import { CrmStore } from '../../../src/modules/crm/store/crm-store.mjs';
import { compareNumbers } from '../../../src/modules/crm/shared/ordering.mjs';

const SCHEMA = argSchema({
  name: requiredArg(textField(1, 3)),
  count: defaultedArg(integerField(0, 9), 1),
  list: defaultedArg(listField(stringField(), 0, 2), []),
  note: optionalArg(nullableField(stringField())),
});

function invalid(args) {
  assert.throws(() => parseArgs(args, SCHEMA), (e) => e.code === 'INVALID_ARGUMENT', JSON.stringify(args));
}

test('argument schema: defaults, absence versus null, normalised text', () => {
  const parsed = parseArgs({ name: ' a  b ' }, SCHEMA);
  assert.deepEqual(parsed, { name: 'a b', count: 1, list: [] });
  assert.equal(Object.hasOwn(parsed, 'note'), false);
  assert.equal(parseArgs({ name: 'a', note: null, count: 3.0 }, SCHEMA).note, null);
  const first = parseArgs({ name: 'a' }, SCHEMA);
  first.list.push('x');
  assert.deepEqual(parseArgs({ name: 'a' }, SCHEMA).list, []);
});

test('argument schema: INVALID_ARGUMENT cases', () => {
  invalid(null);
  invalid([]);
  invalid('x');
  invalid({});
  invalid({ name: 'abcd' });
  invalid({ name: 'a', count: 3.5 });
  invalid({ name: 'a', count: true });
  invalid({ name: 'a', list: ['a', 'b', 'c'] });
  invalid({ name: 'a', list: [1] });
  invalid({ name: 'a', __proto__x: 1 });
  invalid(JSON.parse('{"name":"a","__proto__":{}}'));
});

test('pagination: cursor positions by key, next cursor only when more remain', () => {
  const items = [1, 2, 3, 4, 5];
  const page = (cursorItem, limit) => paginateSorted({ items, compare: compareNumbers, cursorItem, limit, cursorOf: String });
  assert.deepEqual(page(undefined, 2), { page: [1, 2], nextCursor: '2', total: 5 });
  assert.deepEqual(page(2.5, 2), { page: [3, 4], nextCursor: '4', total: 5 });
  assert.deepEqual(page(4, 2), { page: [5], nextCursor: null, total: 5 });
  assert.deepEqual(page(9, 2), { page: [], nextCursor: null, total: 5 });
  assert.deepEqual(page(3, 2), { page: [4, 5], nextCursor: null, total: 5 });
});

test('store: unknown organisations read empty and are not created by reads', () => {
  const store = new CrmStore();
  const org = store.readOrg('x');
  assert.equal(org.findContact('a'), undefined);
  assert.deepEqual(store.toSnapshot(), { format: 'crm/1', orgs: [] });
  store.attachOrg('x', org);
  store.attachOrg('x', store.readOrg('y'));
  assert.equal(store.readOrg('x'), org);
});

test('store: snapshot sorts organisations and records and round-trips', () => {
  const store = new CrmStore();
  for (const id of ['b', 'a']) {
    const org = store.readOrg(id);
    org.addCompany({ company_id: 'Z', name: 'Z', domain: null, created_at: 't', updated_at: 't' });
    org.addCompany({ company_id: 'A', name: 'A', domain: null, created_at: 't', updated_at: 't' });
    store.attachOrg(id, org);
  }
  const snapshot = store.toSnapshot();
  assert.deepEqual(snapshot.orgs.map((o) => o.org), ['a', 'b']);
  assert.deepEqual(snapshot.orgs[0].companies.map((c) => c.company_id), ['A', 'Z']);
  assert.deepEqual(CrmStore.fromSnapshot(snapshot).toSnapshot(), snapshot);
  snapshot.orgs[0].companies[0].name = 'mutated';
  assert.equal(store.readOrg('a').findCompany('A').name, 'A');
  const partial = CrmStore.fromSnapshot({ orgs: [{ org: 'p' }] });
  assert.equal(partial.readOrg('p').activitySeq, 0);
});
