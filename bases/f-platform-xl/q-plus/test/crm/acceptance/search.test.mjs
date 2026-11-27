import { test } from 'node:test';
import assert from 'node:assert/strict';
import { addContact, newCrm, seedDealsAndMerge, seededCrm } from '../support.mjs';

const ids = (r) => r.items.map((c) => c.contact_id);

function flowCrm() {
  return seedDealsAndMerge(seededCrm());
}

test('crm.search_contacts: doc example, name mode', () => {
  const crm = flowCrm();
  const r = crm.call('crm.search_contacts', { org: 'acme', query: 'dur he' }, '2026-04-10T09:02:00Z');
  assert.deepEqual(ids(r), ['C1', 'C4', 'C3']);
  assert.equal(r.next_cursor, null);
  assert.equal(r.total, 3);
  assert.equal(r.items[0].last_activity_at, '2026-03-02T09:13:00Z');
});

test('crm.search_contacts: doc example, phone mode, last_activity sort', () => {
  const crm = flowCrm();
  const r = crm.call('crm.search_contacts', { org: 'acme', query: '6 12 34', status: 'any', sort: 'last_activity', limit: 1 }, '2026-04-10T09:02:00Z');
  assert.deepEqual(ids(r), ['C1']);
  assert.equal(r.next_cursor, 'C1');
  assert.equal(r.total, 2);
  const next = crm.call('crm.search_contacts', { org: 'acme', query: '6 12 34', status: 'any', sort: 'last_activity', limit: 1, cursor: 'C1' });
  assert.deepEqual(ids(next), ['C3']);
  assert.equal(next.next_cursor, null);
});

test('crm.search_contacts: phone mode does not convert national prefixes', () => {
  const crm = flowCrm();
  assert.equal(crm.call('crm.search_contacts', { org: 'acme', query: '06 12' }).total, 0);
  assert.equal(crm.call('crm.search_contacts', { org: 'acme', query: '+33 (6) 12' }).total, 2);
});

test('crm.search_contacts: e-mail mode is a lowercase substring match', () => {
  const crm = flowCrm();
  assert.deepEqual(ids(crm.call('crm.search_contacts', { org: 'acme', query: 'H.DURAND@' })), ['C4']);
  assert.deepEqual(ids(crm.call('crm.search_contacts', { org: 'acme', query: '@durand-ind', status: 'any' })), ['C1', 'C2']);
});

test('crm.search_contacts: filters status, company, tag, has_email, has_phone', () => {
  const crm = flowCrm();
  assert.deepEqual(ids(crm.call('crm.search_contacts', { org: 'acme', status: 'merged' })), ['C2']);
  assert.deepEqual(ids(crm.call('crm.search_contacts', { org: 'acme', company_id: 'CO1', status: 'any' })), ['C1', 'C2']);
  assert.deepEqual(ids(crm.call('crm.search_contacts', { org: 'acme', company_id: 'NOPE' })), []);
  assert.deepEqual(ids(crm.call('crm.search_contacts', { org: 'acme', tag: ' VIP ' })), ['C1']);
  assert.deepEqual(ids(crm.call('crm.search_contacts', { org: 'acme', has_email: false })), ['C3']);
  assert.deepEqual(ids(crm.call('crm.search_contacts', { org: 'acme', has_phone: true, has_email: true })), ['C1']);
  assert.deepEqual(ids(crm.call('crm.search_contacts', { org: 'acme', has_phone: false })), ['C4']);
});

test('crm.search_contacts: created sort and name tie-breaks', () => {
  const crm = newCrm();
  addContact(crm, 'B', {}, '2026-01-02T00:00:00Z');
  addContact(crm, 'A', {}, '2026-01-02T00:00:00Z');
  addContact(crm, 'C', { last_name: 'Ábel' }, '2026-01-01T00:00:00Z');
  assert.deepEqual(ids(crm.call('crm.search_contacts', { org: 'o', sort: 'created' })), ['A', 'B', 'C']);
  assert.deepEqual(ids(crm.call('crm.search_contacts', { org: 'o' })), ['C', 'A', 'B']);
  assert.deepEqual(ids(crm.call('crm.search_contacts', { org: 'o', sort: 'last_activity' })), ['A', 'B', 'C']);
});

test('crm.search_contacts: pagination with a cursor that no longer passes the filters', () => {
  const crm = flowCrm();
  const r = crm.call('crm.search_contacts', { org: 'acme', cursor: 'C2', limit: 1 });
  // C2 is merged (filtered out) but its key durand/helene/C2 still positions the page.
  assert.deepEqual(ids(r), ['C4']);
  assert.equal(r.next_cursor, 'C4');
  assert.equal(r.total, 3);
});

test('crm.search_contacts: INVALID_ARGUMENT', () => {
  const crm = flowCrm();
  for (const args of [
    { org: 'acme', query: '!!!' },
    { org: 'acme', query: '' },
    { org: 'acme', query: 'x'.repeat(101) },
    { org: 'acme', tag: 'not a tag' },
    { org: 'acme', status: 'deleted' },
    { org: 'acme', sort: 'email' },
    { org: 'acme', has_email: 'yes' },
    { org: 'acme', cursor: 'C9' },
    { org: 'acme', limit: 101 },
  ]) {
    assert.equal(crm.call('crm.search_contacts', args).error, 'INVALID_ARGUMENT', JSON.stringify(args));
  }
  assert.deepEqual(crm.call('crm.search_contacts', { org: 'nobody' }), { ok: true, items: [], next_cursor: null, total: 0 });
});
