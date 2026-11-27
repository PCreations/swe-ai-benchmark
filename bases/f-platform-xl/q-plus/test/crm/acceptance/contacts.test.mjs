import { test } from 'node:test';
import assert from 'node:assert/strict';
import { addContact, newCrm, seedContacts, seededCrm } from '../support.mjs';

test('crm.create_contact: doc example (normalisation, tags, automatic attachment)', () => {
  const crm = newCrm();
  crm.call('crm.create_company', { org: 'acme', company_id: 'CO1', name: 'Durand Industries', domain: 'durand-ind.fr' });
  const r = crm.call('crm.create_contact', { org: 'acme', contact_id: 'C1', first_name: 'Hélène', last_name: 'Durand', email: ' Helene.Durand+crm@Durand-Ind.fr ', phone: '06 12 34 56 78', tags: ['VIP', 'prospect', 'vip'] }, '2026-03-02T09:02:00Z');
  assert.deepEqual(r, { ok: true, contact: { contact_id: 'C1', first_name: 'Hélène', last_name: 'Durand', email: 'helene.durand+crm@durand-ind.fr', phone: '+33612345678', country: 'FR', company_id: 'CO1', tags: ['prospect', 'vip'], status: 'active', merged_into: null, created_at: '2026-03-02T09:02:00Z', updated_at: '2026-03-02T09:02:00Z', last_activity_at: null } });
});

test('crm.create_contact: flow contacts C2..C4 (§5.3)', () => {
  const crm = seededCrm();
  const c2 = crm.call('crm.get_contact', { org: 'acme', contact_id: 'C2' }).contact;
  assert.equal(c2.company_id, 'CO1');
  assert.equal(c2.country, 'BE');
  assert.equal(c2.phone, null);
  assert.equal(crm.call('crm.get_contact', { org: 'acme', contact_id: 'C3' }).contact.company_id, null);
  assert.equal(crm.call('crm.get_contact', { org: 'acme', contact_id: 'C4' }).contact.email, 'h.durand@gmail.com');
});

test('crm.create_contact: explicit company_id disables automatic attachment; no match gives null', () => {
  const crm = newCrm();
  crm.call('crm.create_company', { org: 'o', company_id: 'A', name: 'A', domain: 'a.com' });
  crm.call('crm.create_company', { org: 'o', company_id: 'B', name: 'B' });
  assert.equal(addContact(crm, 'X', { email: 'x@a.com', company_id: 'B' }).contact.company_id, 'B');
  assert.equal(addContact(crm, 'Y', { email: 'y@sub.a.com' }).contact.company_id, null);
  assert.equal(addContact(crm, 'Z', { email: null, phone: '+33612345678' }).contact.company_id, null);
});

test('crm.create_contact: INVALID_ARGUMENT cases', () => {
  const crm = newCrm();
  const base = { org: 'o', contact_id: 'C', first_name: 'A', last_name: 'B', email: 'a@b.fr' };
  const bad = [
    { ...base, email: 'a..b@x.fr' },
    { ...base, phone: '06-12-AB' },
    { ...base, phone: '0612345678', country: 'IT' },
    { ...base, tags: ['ok', 'not ok'] },
    { ...base, tags: Array.from({ length: 11 }, (_, i) => `t${i}`) },
    { ...base, tags: 'vip' },
    { ...base, email: null },
    { org: 'o', contact_id: 'C', first_name: 'A', last_name: 'B' },
    { ...base, first_name: '' },
    { ...base, last_name: 'x'.repeat(81) },
    { ...base, company_id: 'bad id' },
    { ...base, status: 'active' },
  ];
  for (const args of bad) {
    assert.equal(crm.call('crm.create_contact', args).error, 'INVALID_ARGUMENT', JSON.stringify(args));
  }
  assert.equal(crm.dirtyCount(), 0);
});

test('crm.create_contact: phone interpreted with country', () => {
  const crm = newCrm();
  assert.equal(addContact(crm, 'B', { phone: '0470 12 34 56', country: 'BE' }).contact.phone, '+32470123456');
});

test('crm.create_contact: ALREADY_EXISTS, including a merged contact id', () => {
  const crm = seededCrm();
  crm.call('crm.merge_contacts', { org: 'acme', primary_id: 'C1', secondary_id: 'C2' });
  const r = crm.call('crm.create_contact', { org: 'acme', contact_id: 'C2', first_name: 'A', last_name: 'B', email: 'z@z.fr' });
  assert.deepEqual(r, { ok: false, error: 'ALREADY_EXISTS' });
});

test('crm.create_contact: NOT_FOUND for an unknown company', () => {
  const crm = newCrm();
  const r = crm.call('crm.create_contact', { org: 'o', contact_id: 'C', first_name: 'A', last_name: 'B', email: 'a@b.fr', company_id: 'NOPE' });
  assert.deepEqual(r, { ok: false, error: 'NOT_FOUND' });
  assert.deepEqual(crm.module.snapshot().orgs, []);
});

test('crm.update_contact: doc example, removing the only coordinate is FAILED_PRECONDITION', () => {
  const crm = seededCrm();
  const r = crm.call('crm.update_contact', { org: 'acme', contact_id: 'C3', phone: null }, '2026-04-10T09:03:00Z');
  assert.deepEqual(r, { ok: false, error: 'FAILED_PRECONDITION' });
});

test('crm.update_contact: applies normalised fields, keeps phone when only country changes', () => {
  const crm = newCrm();
  crm.call('crm.create_company', { org: 'o', company_id: 'K', name: 'K' });
  addContact(crm, 'C', { phone: '0612345678' }, '2026-01-01T00:00:00Z');
  const r = crm.call('crm.update_contact', { org: 'o', contact_id: 'C', country: 'BE', first_name: ' Zoé ', tags: ['B', 'a'], company_id: 'K', email: null }, '2026-01-02T00:00:00Z');
  assert.equal(r.contact.phone, '+33612345678');
  assert.equal(r.contact.country, 'BE');
  assert.equal(r.contact.first_name, 'Zoé');
  assert.deepEqual(r.contact.tags, ['a', 'b']);
  assert.equal(r.contact.company_id, 'K');
  assert.equal(r.contact.email, null);
  assert.equal(r.contact.updated_at, '2026-01-02T00:00:00Z');
  assert.equal(r.contact.created_at, '2026-01-01T00:00:00Z');
});

test('crm.update_contact: phone uses the effective country', () => {
  const crm = newCrm();
  addContact(crm, 'C', { country: 'BE' });
  assert.equal(crm.call('crm.update_contact', { org: 'o', contact_id: 'C', phone: '0470123456' }).contact.phone, '+32470123456');
  assert.equal(crm.call('crm.update_contact', { org: 'o', contact_id: 'C', phone: '0612345678', country: 'FR' }).contact.phone, '+33612345678');
  assert.equal(crm.call('crm.update_contact', { org: 'o', contact_id: 'C', company_id: null }).contact.company_id, null);
});

test('crm.update_contact: INVALID_ARGUMENT at step 1 (shape, nothing to update, e-mail, tags)', () => {
  const crm = newCrm();
  for (const args of [
    { org: 'o', contact_id: 'C' },
    { org: 'o', contact_id: 'C', email: 'nope' },
    { org: 'o', contact_id: 'C', tags: ['é'] },
    { org: 'o', contact_id: 'C', country: 'fr' },
  ]) {
    assert.equal(crm.call('crm.update_contact', args).error, 'INVALID_ARGUMENT', JSON.stringify(args));
  }
});

test('crm.update_contact: NOT_FOUND then FAILED_PRECONDITION (merged) then late INVALID_ARGUMENT (phone)', () => {
  const crm = seededCrm();
  assert.equal(crm.call('crm.update_contact', { org: 'acme', contact_id: 'C9', phone: 'xx' }).error, 'NOT_FOUND');
  crm.call('crm.merge_contacts', { org: 'acme', primary_id: 'C1', secondary_id: 'C2' });
  assert.equal(crm.call('crm.update_contact', { org: 'acme', contact_id: 'C2', phone: 'xx' }).error, 'FAILED_PRECONDITION');
  assert.equal(crm.call('crm.update_contact', { org: 'acme', contact_id: 'C1', phone: 'xx', company_id: 'NOPE' }).error, 'INVALID_ARGUMENT');
  assert.equal(crm.call('crm.update_contact', { org: 'acme', contact_id: 'C1', company_id: 'NOPE' }).error, 'NOT_FOUND');
});

test('crm.update_contact: failure leaves the contact untouched', () => {
  const crm = seededCrm();
  const before = crm.call('crm.get_contact', { org: 'acme', contact_id: 'C3' });
  crm.call('crm.update_contact', { org: 'acme', contact_id: 'C3', first_name: 'X', phone: null });
  assert.deepEqual(crm.call('crm.get_contact', { org: 'acme', contact_id: 'C3' }), before);
});

test('crm.get_contact: doc example on the merged contact C2', () => {
  const crm = seededCrm();
  crm.call('crm.create_deal', { org: 'acme', deal_id: 'D1', contact_id: 'C2', title: 'Licence annuelle', amount_cents: 1250050, expected_close: '2026-04-30' }, '2026-03-02T09:10:00Z');
  crm.call('crm.log_activity', { org: 'acme', contact_id: 'C2', kind: 'call', subject: 'Premier appel', deal_id: 'D1', occurred_at: '2026-03-01T15:00:00Z' }, '2026-03-02T09:12:00Z');
  crm.call('crm.merge_contacts', { org: 'acme', primary_id: 'C1', secondary_id: 'C2', prefer: ['email'] }, '2026-03-02T09:13:00Z');
  const r = crm.call('crm.get_contact', { org: 'acme', contact_id: 'C2' }, '2026-03-02T09:14:00Z');
  assert.deepEqual(r, { ok: true, contact: { contact_id: 'C2', first_name: 'helene', last_name: 'DURAND', email: 'helene.durand@durand-ind.fr', phone: null, country: 'BE', company_id: 'CO1', tags: [], status: 'merged', merged_into: 'C1', created_at: '2026-03-02T09:03:00Z', updated_at: '2026-03-02T09:13:00Z', last_activity_at: '2026-03-01T15:00:00Z' }, deal_ids: [], activity_count: 0 });
});

test('crm.get_contact: deal ids sorted by code points and activity count', () => {
  const crm = newCrm();
  addContact(crm, 'C');
  for (const id of ['b', 'A', 'a']) {
    crm.call('crm.create_deal', { org: 'o', deal_id: id, contact_id: 'C', title: 't', amount_cents: 1 });
  }
  crm.call('crm.log_activity', { org: 'o', contact_id: 'C', kind: 'note', subject: 's' });
  const r = crm.call('crm.get_contact', { org: 'o', contact_id: 'C' });
  assert.deepEqual(r.deal_ids, ['A', 'a', 'b']);
  assert.equal(r.activity_count, 1);
});

test('crm.get_contact: INVALID_ARGUMENT and NOT_FOUND', () => {
  const crm = seedContacts(newCrm());
  assert.equal(crm.call('crm.get_contact', { org: 'acme' }).error, 'INVALID_ARGUMENT');
  assert.equal(crm.call('crm.get_contact', { org: 'acme', contact_id: 'C1', x: 1 }).error, 'INVALID_ARGUMENT');
  assert.equal(crm.call('crm.get_contact', { org: 'acme', contact_id: 'C9' }).error, 'NOT_FOUND');
  assert.equal(crm.call('crm.get_contact', { org: 'other', contact_id: 'C1' }).error, 'NOT_FOUND');
});

test('identifiers such as __proto__ or constructor are ordinary keys', () => {
  const crm = newCrm();
  for (const id of ['__proto__', 'constructor', 'toString']) {
    assert.equal(crm.call('crm.create_company', { org: id, company_id: id, name: id }).ok, true);
    assert.equal(crm.call('crm.create_contact', { org: id, contact_id: id, first_name: 'A', last_name: 'B', email: 'a@b.fr', company_id: id }).contact.company_id, id);
    assert.equal(crm.call('crm.get_contact', { org: id, contact_id: id }).contact.contact_id, id);
  }
  assert.equal(crm.call('crm.get_contact', { org: 'x', contact_id: 'hasOwnProperty' }).error, 'NOT_FOUND');
});
