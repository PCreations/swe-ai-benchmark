import { test } from 'node:test';
import assert from 'node:assert/strict';
import { addContact, newCrm, seededCrm } from '../support.mjs';

test('crm.normalize: doc examples', () => {
  const crm = newCrm();
  assert.deepEqual(crm.call('crm.normalize', { org: 'acme', email: 'J.Doe+News@GoogleMail.com', phone: '0041 (0)79 123 45 67' }), {
    ok: true,
    email: { valid: true, value: 'j.doe+news@googlemail.com', key: 'jdoe@gmail.com', reason: null },
    phone: { valid: false, value: null, reason: 'length' },
  });
  assert.deepEqual(crm.call('crm.normalize', { org: 'acme', phone: '(212) 555-0100', country: 'US' }), {
    ok: true,
    phone: { valid: true, value: '+12125550100', reason: null },
  });
});

test('crm.normalize: invalid e-mail is reported, not an error; no write', () => {
  const crm = newCrm();
  assert.deepEqual(crm.call('crm.normalize', { org: 'o', email: 'a@b@c.fr' }), { ok: true, email: { valid: false, value: null, key: null, reason: 'at_sign' } });
  assert.equal(crm.dirtyCount(), 0);
});

test('crm.normalize: INVALID_ARGUMENT', () => {
  const crm = newCrm();
  assert.equal(crm.call('crm.normalize', { org: 'o' }).error, 'INVALID_ARGUMENT');
  assert.equal(crm.call('crm.normalize', { org: 'o', country: 'FR' }).error, 'INVALID_ARGUMENT');
  assert.equal(crm.call('crm.normalize', { org: 'o', email: null }).error, 'INVALID_ARGUMENT');
  assert.equal(crm.call('crm.normalize', { org: 'o', phone: '1', country: 'XX' }).error, 'INVALID_ARGUMENT');
});

test('crm.find_duplicates: doc example', () => {
  const crm = seededCrm();
  assert.deepEqual(crm.call('crm.find_duplicates', { org: 'acme', contact_id: 'C1', min_score: 10 }, '2026-03-02T09:07:00Z'), {
    ok: true,
    contact_id: 'C1',
    candidates: [
      { contact_id: 'C2', score: 90, level: 'high', reasons: ['email', 'name', 'company'] },
      { contact_id: 'C3', score: 60, level: 'medium', reasons: ['phone', 'name_swapped'] },
      { contact_id: 'C4', score: 15, level: 'low', reasons: ['last_name_initial'] },
    ],
  });
});

test('crm.find_duplicates: defaults min_score 50 and limit; ties by contact id', () => {
  const crm = seededCrm();
  assert.deepEqual(crm.call('crm.find_duplicates', { org: 'acme', contact_id: 'C1' }).candidates.map((c) => c.contact_id), ['C2', 'C3']);
  assert.deepEqual(crm.call('crm.find_duplicates', { org: 'acme', contact_id: 'C1', min_score: 10, limit: 1 }).candidates.map((c) => c.contact_id), ['C2']);
  const twins = newCrm();
  for (const id of ['B', 'A', 'C']) {
    addContact(twins, id, { email: 'same@x.org' });
  }
  assert.deepEqual(twins.call('crm.find_duplicates', { org: 'o', contact_id: 'B' }).candidates.map((c) => [c.contact_id, c.score]), [['A', 80], ['C', 80]]);
});

test('crm.find_duplicates: score is capped at 100', () => {
  const crm = newCrm();
  crm.call('crm.create_company', { org: 'o', company_id: 'K', name: 'K' });
  addContact(crm, 'A', { phone: '+33612345678', company_id: 'K' });
  addContact(crm, 'B', { email: 'a@x.org', phone: '+33612345678', company_id: 'K' });
  const [candidate] = crm.call('crm.find_duplicates', { org: 'o', contact_id: 'A' }).candidates;
  assert.deepEqual(candidate, { contact_id: 'B', score: 100, level: 'high', reasons: ['email', 'phone', 'name', 'company'] });
});

test('crm.find_duplicates: merged contacts are excluded; errors', () => {
  const crm = seededCrm();
  crm.call('crm.merge_contacts', { org: 'acme', primary_id: 'C1', secondary_id: 'C2' });
  assert.deepEqual(crm.call('crm.find_duplicates', { org: 'acme', contact_id: 'C1', min_score: 10 }).candidates.map((c) => c.contact_id), ['C3', 'C4']);
  assert.equal(crm.call('crm.find_duplicates', { org: 'acme', contact_id: 'C2' }).error, 'FAILED_PRECONDITION');
  assert.equal(crm.call('crm.find_duplicates', { org: 'acme', contact_id: 'C9' }).error, 'NOT_FOUND');
  assert.equal(crm.call('crm.find_duplicates', { org: 'acme', contact_id: 'C1', min_score: 0 }).error, 'INVALID_ARGUMENT');
  assert.equal(crm.call('crm.find_duplicates', { org: 'acme', contact_id: 'C1', limit: 51 }).error, 'INVALID_ARGUMENT');
  assert.equal(crm.call('crm.find_duplicates', { org: 'acme', contact_id: 'C1', limit: 2.5 }).error, 'INVALID_ARGUMENT');
});

test('crm.scan_duplicates: doc example, two pages', () => {
  const crm = seededCrm();
  assert.deepEqual(crm.call('crm.scan_duplicates', { org: 'acme', min_score: 10, limit: 2 }), {
    ok: true,
    pairs: [
      { contact_ids: ['C1', 'C2'], score: 90, level: 'high', reasons: ['email', 'name', 'company'] },
      { contact_ids: ['C1', 'C3'], score: 60, level: 'medium', reasons: ['phone', 'name_swapped'] },
    ],
    next_cursor: 'C1:C3',
    total: 5,
  });
  assert.deepEqual(crm.call('crm.scan_duplicates', { org: 'acme', min_score: 10, limit: 2, cursor: 'C1:C3' }), {
    ok: true,
    pairs: [
      { contact_ids: ['C2', 'C3'], score: 20, level: 'low', reasons: ['name_swapped'] },
      { contact_ids: ['C1', 'C4'], score: 15, level: 'low', reasons: ['last_name_initial'] },
    ],
    next_cursor: 'C1:C4',
    total: 5,
  });
  const last = crm.call('crm.scan_duplicates', { org: 'acme', min_score: 10, limit: 2, cursor: 'C1:C4' });
  assert.deepEqual(last.pairs.map((p) => p.contact_ids), [['C2', 'C4']]);
  assert.equal(last.next_cursor, null);
});

test('crm.scan_duplicates: cursor keyed on the current score even when filtered out', () => {
  const crm = seededCrm();
  // C3/C4 score 0: below min_score, its key (0, C3, C4) sits after every listed pair.
  assert.deepEqual(crm.call('crm.scan_duplicates', { org: 'acme', min_score: 10, cursor: 'C3:C4' }).pairs, []);
  crm.call('crm.merge_contacts', { org: 'acme', primary_id: 'C1', secondary_id: 'C2' });
  const r = crm.call('crm.scan_duplicates', { org: 'acme', min_score: 10, cursor: 'C1:C2' });
  assert.equal(r.total, 2);
});

test('crm.scan_duplicates: empty organisation and invalid cursors', () => {
  const crm = seededCrm();
  assert.deepEqual(crm.call('crm.scan_duplicates', { org: 'none' }), { ok: true, pairs: [], next_cursor: null, total: 0 });
  for (const cursor of ['C1', 'C1:C2:C3', 'C2:C1', 'C1:C1', 'C1:C9', ':C1', 'C 1:C2', 7]) {
    assert.equal(crm.call('crm.scan_duplicates', { org: 'acme', cursor }).error, 'INVALID_ARGUMENT', String(cursor));
  }
  assert.equal(crm.call('crm.scan_duplicates', { org: 'acme', limit: 101 }).error, 'INVALID_ARGUMENT');
});
