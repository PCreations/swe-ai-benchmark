import { test } from 'node:test';
import assert from 'node:assert/strict';
import { addContact, addDeal, newCrm, seedDealsAndMerge, seededCrm } from '../support.mjs';

test('crm.log_activity: doc example', () => {
  const crm = seededCrm();
  crm.call('crm.create_deal', { org: 'acme', deal_id: 'D1', contact_id: 'C2', title: 'Licence annuelle', amount_cents: 1250050 }, '2026-03-02T09:10:00Z');
  const r = crm.call('crm.log_activity', { org: 'acme', contact_id: 'C2', kind: 'call', subject: 'Premier appel', deal_id: 'D1', occurred_at: '2026-03-01T15:00:00Z' }, '2026-03-02T09:12:00Z');
  assert.deepEqual(r, { ok: true, activity: { activity_id: 'ACT-000001', contact_id: 'C2', deal_id: 'D1', kind: 'call', subject: 'Premier appel', occurred_at: '2026-03-01T15:00:00Z', logged_at: '2026-03-02T09:12:00Z' } });
  const c2 = crm.call('crm.get_contact', { org: 'acme', contact_id: 'C2' }).contact;
  assert.equal(c2.last_activity_at, '2026-03-01T15:00:00Z');
  assert.equal(c2.updated_at, '2026-03-02T09:03:00Z');
});

test('crm.log_activity: defaults, last_activity_at only moves forward, per-organisation sequence', () => {
  const crm = newCrm();
  addContact(crm, 'C');
  const first = crm.call('crm.log_activity', { org: 'o', contact_id: 'C', kind: 'note', subject: '  hello   world ' }, '2026-03-05T00:00:00Z');
  assert.equal(first.activity.occurred_at, '2026-03-05T00:00:00Z');
  assert.equal(first.activity.deal_id, null);
  assert.equal(first.activity.subject, 'hello world');
  crm.call('crm.log_activity', { org: 'o', contact_id: 'C', kind: 'meeting', subject: 's', occurred_at: '2026-03-01T00:00:00Z' }, '2026-03-06T00:00:00Z');
  assert.equal(crm.call('crm.get_contact', { org: 'o', contact_id: 'C' }).contact.last_activity_at, '2026-03-05T00:00:00Z');
  crm.call('crm.create_contact', { org: 'p', contact_id: 'C', first_name: 'A', last_name: 'B', email: 'a@b.fr' });
  assert.equal(crm.call('crm.log_activity', { org: 'p', contact_id: 'C', kind: 'email', subject: 's' }).activity.activity_id, 'ACT-000001');
});

test('crm.log_activity: INVALID_ARGUMENT', () => {
  const crm = newCrm();
  addContact(crm, 'C');
  const base = { org: 'o', contact_id: 'C', kind: 'call', subject: 's' };
  for (const args of [
    { ...base, kind: 'merge' },
    { ...base, kind: 'sms' },
    { ...base, subject: ' ' },
    { ...base, subject: 'x'.repeat(201) },
    { ...base, occurred_at: '2026-03-01T24:00:00Z' },
    { ...base, occurred_at: '2026-03-01' },
    { ...base, deal_id: null },
  ]) {
    assert.equal(crm.call('crm.log_activity', args).error, 'INVALID_ARGUMENT', JSON.stringify(args));
  }
});

test('crm.log_activity: NOT_FOUND, FAILED_PRECONDITION, CONFLICT, OUT_OF_RANGE in order', () => {
  const crm = newCrm();
  addContact(crm, 'C');
  addContact(crm, 'O');
  addContact(crm, 'M');
  addDeal(crm, 'D', 'O');
  const base = { org: 'o', kind: 'call', subject: 's' };
  assert.equal(crm.call('crm.log_activity', { ...base, contact_id: 'X' }).error, 'NOT_FOUND');
  crm.call('crm.merge_contacts', { org: 'o', primary_id: 'C', secondary_id: 'M' });
  assert.equal(crm.call('crm.log_activity', { ...base, contact_id: 'M', deal_id: 'NOPE' }).error, 'FAILED_PRECONDITION');
  assert.equal(crm.call('crm.log_activity', { ...base, contact_id: 'C', deal_id: 'NOPE' }).error, 'NOT_FOUND');
  assert.equal(crm.call('crm.log_activity', { ...base, contact_id: 'C', deal_id: 'D', occurred_at: '2099-01-01T00:00:00Z' }).error, 'CONFLICT');
  assert.equal(crm.call('crm.log_activity', { ...base, contact_id: 'C', occurred_at: '2026-03-02T09:00:01Z' }, '2026-03-02T09:00:00Z').error, 'OUT_OF_RANGE');
  // Failed calls consumed no sequence number.
  assert.equal(crm.call('crm.log_activity', { ...base, contact_id: 'O', deal_id: 'D' }).activity.activity_id, 'ACT-000002');
});

test('crm.list_activities: doc example, two pages', () => {
  const crm = seedDealsAndMerge(seededCrm());
  assert.deepEqual(crm.call('crm.list_activities', { org: 'acme', contact_id: 'C1', limit: 1 }, '2026-04-10T09:01:00Z'), {
    ok: true,
    items: [{ activity_id: 'ACT-000002', contact_id: 'C1', deal_id: null, kind: 'merge', subject: 'merged C2', occurred_at: '2026-03-02T09:13:00Z', logged_at: '2026-03-02T09:13:00Z' }],
    next_cursor: 'ACT-000002',
    total: 2,
  });
  assert.deepEqual(crm.call('crm.list_activities', { org: 'acme', contact_id: 'C1', limit: 1, cursor: 'ACT-000002' }, '2026-04-10T09:01:00Z'), {
    ok: true,
    items: [{ activity_id: 'ACT-000001', contact_id: 'C1', deal_id: 'D1', kind: 'call', subject: 'Premier appel', occurred_at: '2026-03-01T15:00:00Z', logged_at: '2026-03-02T09:12:00Z' }],
    next_cursor: null,
    total: 2,
  });
});

test('crm.list_activities: merged contact lists nothing; filters by kind and deal', () => {
  const crm = seedDealsAndMerge(seededCrm());
  assert.deepEqual(crm.call('crm.list_activities', { org: 'acme', contact_id: 'C2' }), { ok: true, items: [], next_cursor: null, total: 0 });
  assert.deepEqual(crm.call('crm.list_activities', { org: 'acme', contact_id: 'C1', kind: 'merge' }).items.map((a) => a.activity_id), ['ACT-000002']);
  assert.deepEqual(crm.call('crm.list_activities', { org: 'acme', contact_id: 'C1', deal_id: 'D1' }).items.map((a) => a.activity_id), ['ACT-000001']);
});

test('crm.list_activities: ties on occurred_at are broken by numeric sequence descending', () => {
  const crm = newCrm();
  addContact(crm, 'C');
  for (let i = 0; i < 3; i += 1) {
    crm.call('crm.log_activity', { org: 'o', contact_id: 'C', kind: 'note', subject: `n${i}`, occurred_at: '2026-01-01T00:00:00Z' });
  }
  const page = crm.call('crm.list_activities', { org: 'o', contact_id: 'C', limit: 2 });
  assert.deepEqual(page.items.map((a) => a.activity_id), ['ACT-000003', 'ACT-000002']);
  assert.equal(page.next_cursor, 'ACT-000002');
  // A cursor from another contact of the organisation is valid: its key positions the page.
  addContact(crm, 'D');
  crm.call('crm.log_activity', { org: 'o', contact_id: 'D', kind: 'note', subject: 'd', occurred_at: '2026-01-01T00:00:00Z' });
  assert.deepEqual(crm.call('crm.list_activities', { org: 'o', contact_id: 'C', cursor: 'ACT-000004' }).items.map((a) => a.activity_id), ['ACT-000003', 'ACT-000002', 'ACT-000001']);
});

test('crm.list_activities: INVALID_ARGUMENT and NOT_FOUND', () => {
  const crm = seedDealsAndMerge(seededCrm());
  assert.equal(crm.call('crm.list_activities', { org: 'acme', contact_id: 'C9' }).error, 'NOT_FOUND');
  assert.equal(crm.call('crm.list_activities', { org: 'acme', contact_id: 'C9', cursor: 'ACT-999999' }).error, 'NOT_FOUND');
  assert.equal(crm.call('crm.list_activities', { org: 'acme', contact_id: 'C1', cursor: 'ACT-999999' }).error, 'INVALID_ARGUMENT');
  assert.equal(crm.call('crm.list_activities', { org: 'acme', contact_id: 'C1', limit: 0 }).error, 'INVALID_ARGUMENT');
  assert.equal(crm.call('crm.list_activities', { org: 'acme', contact_id: 'C1', kind: 'sms' }).error, 'INVALID_ARGUMENT');
});
