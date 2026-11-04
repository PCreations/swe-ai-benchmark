import { test } from 'node:test';
import assert from 'node:assert/strict';
import { addContact, addDeal, newCrm, seedDealsAndMerge, seededCrm } from '../support.mjs';

test('crm.merge_contacts: doc example', () => {
  const crm = seededCrm();
  crm.call('crm.create_deal', { org: 'acme', deal_id: 'D1', contact_id: 'C2', title: 'Licence annuelle', amount_cents: 1250050, expected_close: '2026-04-30' }, '2026-03-02T09:10:00Z');
  crm.call('crm.create_deal', { org: 'acme', deal_id: 'D2', contact_id: 'C1', title: 'Audit', amount_cents: 333333, stage: 'proposal' }, '2026-03-02T09:11:00Z');
  crm.call('crm.log_activity', { org: 'acme', contact_id: 'C2', kind: 'call', subject: 'Premier appel', deal_id: 'D1', occurred_at: '2026-03-01T15:00:00Z' }, '2026-03-02T09:12:00Z');
  const r = crm.call('crm.merge_contacts', { org: 'acme', primary_id: 'C1', secondary_id: 'C2', prefer: ['email'] }, '2026-03-02T09:13:00Z');
  assert.deepEqual(r, { ok: true, contact: { contact_id: 'C1', first_name: 'Hélène', last_name: 'Durand', email: 'helene.durand@durand-ind.fr', phone: '+33612345678', country: 'FR', company_id: 'CO1', tags: ['prospect', 'vip'], status: 'active', merged_into: null, created_at: '2026-03-02T09:02:00Z', updated_at: '2026-03-02T09:13:00Z', last_activity_at: '2026-03-02T09:13:00Z' }, moved_deals: 1, moved_activities: 1 });
  const d1 = crm.call('crm.get_deal', { org: 'acme', deal_id: 'D1' }).deal;
  assert.equal(d1.contact_id, 'C1');
  assert.equal(d1.updated_at, '2026-03-02T09:10:00Z');
  assert.deepEqual(crm.call('crm.get_contact', { org: 'acme', contact_id: 'C1' }).deal_ids, ['D1', 'D2']);
  assert.equal(crm.call('crm.get_contact', { org: 'acme', contact_id: 'C1' }).activity_count, 2);
});

test('crm.merge_contacts: conservation rules without prefer', () => {
  const crm = newCrm();
  crm.call('crm.create_company', { org: 'o', company_id: 'K', name: 'K' });
  addContact(crm, 'P', { email: null, phone: '+33612345678', tags: ['a'] }, '2026-02-01T00:00:00Z');
  addContact(crm, 'S', { first_name: 'Bob', email: 's@x.org', country: 'BE', company_id: 'K', tags: ['b', 'a'] }, '2026-01-01T00:00:00Z');
  const c = crm.call('crm.merge_contacts', { org: 'o', primary_id: 'P', secondary_id: 'S' }, '2026-03-01T00:00:00Z').contact;
  assert.equal(c.first_name, 'Ann');
  assert.equal(c.email, 's@x.org');
  assert.equal(c.phone, '+33612345678');
  assert.equal(c.country, 'FR');
  assert.equal(c.company_id, 'K');
  assert.deepEqual(c.tags, ['a', 'b']);
  assert.equal(c.created_at, '2026-01-01T00:00:00Z');
});

test('crm.merge_contacts: prefer takes the secondary values, country follows the phone', () => {
  const crm = newCrm();
  addContact(crm, 'P', { phone: '+33612345678' });
  addContact(crm, 'S', { first_name: 'Bob', last_name: 'Ray', phone: '0470123456', country: 'BE' });
  const c = crm.call('crm.merge_contacts', { org: 'o', primary_id: 'P', secondary_id: 'S', prefer: ['first_name', 'phone', 'phone', 'company_id'] }).contact;
  assert.equal(c.first_name, 'Bob');
  assert.equal(c.last_name, 'Lee');
  assert.equal(c.phone, '+32470123456');
  assert.equal(c.country, 'BE');
  assert.equal(c.company_id, null);
});

test('crm.merge_contacts: no phone on either side keeps the primary country', () => {
  const crm = newCrm();
  addContact(crm, 'P', { country: 'DE' });
  addContact(crm, 'S', { country: 'BE' });
  assert.equal(crm.call('crm.merge_contacts', { org: 'o', primary_id: 'P', secondary_id: 'S', prefer: ['phone'] }).contact.country, 'DE');
});

test('crm.merge_contacts: merge activity consumes a sequence number', () => {
  const crm = seedDealsAndMerge(seededCrm());
  const r = crm.call('crm.log_activity', { org: 'acme', contact_id: 'C1', kind: 'note', subject: 'n' }, '2026-03-03T00:00:00Z');
  assert.equal(r.activity.activity_id, 'ACT-000003');
});

test('crm.merge_contacts: INVALID_ARGUMENT', () => {
  const crm = newCrm();
  addContact(crm, 'P');
  for (const args of [
    { org: 'o', primary_id: 'P', secondary_id: 'P' },
    { org: 'o', primary_id: 'P', secondary_id: 'S', prefer: ['tags'] },
    { org: 'o', primary_id: 'P', secondary_id: 'S', prefer: ['email', 'email', 'email', 'email', 'email', 'email'] },
    { org: 'o', primary_id: 'P' },
  ]) {
    assert.equal(crm.call('crm.merge_contacts', args).error, 'INVALID_ARGUMENT', JSON.stringify(args));
  }
});

test('crm.merge_contacts: NOT_FOUND (primary then secondary) and FAILED_PRECONDITION', () => {
  const crm = newCrm();
  addContact(crm, 'P');
  addContact(crm, 'S');
  addContact(crm, 'T');
  assert.equal(crm.call('crm.merge_contacts', { org: 'o', primary_id: 'X', secondary_id: 'S' }).error, 'NOT_FOUND');
  assert.equal(crm.call('crm.merge_contacts', { org: 'o', primary_id: 'P', secondary_id: 'X' }).error, 'NOT_FOUND');
  addDeal(crm, 'D', 'S');
  assert.equal(crm.call('crm.merge_contacts', { org: 'o', primary_id: 'P', secondary_id: 'S' }).moved_deals, 1);
  const dirty = crm.dirtyCount();
  assert.equal(crm.call('crm.merge_contacts', { org: 'o', primary_id: 'T', secondary_id: 'S' }).error, 'FAILED_PRECONDITION');
  assert.equal(crm.call('crm.merge_contacts', { org: 'o', primary_id: 'S', secondary_id: 'T' }).error, 'FAILED_PRECONDITION');
  assert.equal(crm.dirtyCount(), dirty);
});
