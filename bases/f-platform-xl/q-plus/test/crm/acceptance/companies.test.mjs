import { test } from 'node:test';
import assert from 'node:assert/strict';
import { newCrm } from '../support.mjs';

test('crm.create_company: doc example normalises name and domain', () => {
  const crm = newCrm();
  const r = crm.call('crm.create_company', { org: 'acme', company_id: 'CO1', name: '  Durand   Industries ', domain: 'WWW.Durand-Ind.FR' }, '2026-03-02T09:00:00Z');
  assert.deepEqual(r, { ok: true, company: { company_id: 'CO1', name: 'Durand Industries', domain: 'durand-ind.fr', created_at: '2026-03-02T09:00:00Z', updated_at: '2026-03-02T09:00:00Z' } });
  assert.equal(crm.dirtyCount(), 1);
});

test('crm.create_company: CONFLICT on a domain already carried (doc example)', () => {
  const crm = newCrm();
  crm.call('crm.create_company', { org: 'acme', company_id: 'CO1', name: 'Durand', domain: 'WWW.Durand-Ind.FR' });
  const r = crm.call('crm.create_company', { org: 'acme', company_id: 'CO2', name: 'Autre', domain: 'durand-ind.fr' }, '2026-03-02T09:01:00Z');
  assert.deepEqual(r, { ok: false, error: 'CONFLICT' });
  assert.equal(crm.dirtyCount(), 1);
});

test('crm.create_company: domain absent or null means no domain', () => {
  const crm = newCrm();
  assert.equal(crm.call('crm.create_company', { org: 'o', company_id: 'A', name: 'A' }).company.domain, null);
  assert.equal(crm.call('crm.create_company', { org: 'o', company_id: 'B', name: 'B', domain: null }).company.domain, null);
});

test('crm.create_company: ALREADY_EXISTS before CONFLICT', () => {
  const crm = newCrm();
  crm.call('crm.create_company', { org: 'o', company_id: 'A', name: 'A', domain: 'a.com' });
  assert.equal(crm.call('crm.create_company', { org: 'o', company_id: 'A', name: 'B', domain: 'a.com' }).error, 'ALREADY_EXISTS');
});

test('crm.create_company: INVALID_ARGUMENT cases', () => {
  const crm = newCrm();
  const bad = [
    null,
    [],
    { org: 'o', company_id: 'A' },
    { org: 'o', company_id: 'A', name: '   ' },
    { org: 'o', company_id: 'A', name: 'x'.repeat(121) },
    { org: 'o', company_id: 'A', name: 'A', extra: 1 },
    { org: 'o', company_id: 'A b', name: 'A' },
    { org: 'o', company_id: 'A', name: 'A', domain: 'www.fr x' },
    { org: 'o', company_id: 'A', name: 'A', domain: 'localhost' },
    { org: 'o', company_id: 'A', name: 'A', domain: 12 },
    { org: '', company_id: 'A', name: 'A' },
  ];
  for (const args of bad) {
    assert.deepEqual(crm.call('crm.create_company', args), { ok: false, error: 'INVALID_ARGUMENT' }, JSON.stringify(args));
  }
  assert.equal(crm.dirtyCount(), 0);
  assert.deepEqual(crm.module.snapshot().orgs, []);
});

test('crm.create_company: organisations are isolated', () => {
  const crm = newCrm();
  crm.call('crm.create_company', { org: 'a', company_id: 'X', name: 'X', domain: 'x.com' });
  assert.equal(crm.call('crm.create_company', { org: 'b', company_id: 'X', name: 'X', domain: 'x.com' }).ok, true);
});

test('crm.update_company: replaces fields and always moves updated_at', () => {
  const crm = newCrm();
  crm.call('crm.create_company', { org: 'o', company_id: 'A', name: 'A', domain: 'a.com' }, '2026-01-01T00:00:00Z');
  const r = crm.call('crm.update_company', { org: 'o', company_id: 'A', domain: 'a.com' }, '2026-01-02T00:00:00Z');
  assert.deepEqual(r.company, { company_id: 'A', name: 'A', domain: 'a.com', created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-02T00:00:00Z' });
  const renamed = crm.call('crm.update_company', { org: 'o', company_id: 'A', name: ' New  name ', domain: null }, '2026-01-03T00:00:00Z');
  assert.equal(renamed.company.name, 'New name');
  assert.equal(renamed.company.domain, null);
});

test('crm.update_company: name only keeps the domain', () => {
  const crm = newCrm();
  crm.call('crm.create_company', { org: 'o', company_id: 'A', name: 'A', domain: 'a.com' });
  assert.equal(crm.call('crm.update_company', { org: 'o', company_id: 'A', name: 'B' }).company.domain, 'a.com');
});

test('crm.update_company: INVALID_ARGUMENT without name nor domain, or with an invalid domain', () => {
  const crm = newCrm();
  crm.call('crm.create_company', { org: 'o', company_id: 'A', name: 'A' });
  assert.equal(crm.call('crm.update_company', { org: 'o', company_id: 'A' }).error, 'INVALID_ARGUMENT');
  assert.equal(crm.call('crm.update_company', { org: 'o', company_id: 'A', domain: 'bad' }).error, 'INVALID_ARGUMENT');
  assert.equal(crm.call('crm.update_company', { org: 'o', company_id: 'Z', domain: 'bad' }).error, 'INVALID_ARGUMENT');
});

test('crm.update_company: NOT_FOUND for an unknown company', () => {
  const crm = newCrm();
  assert.deepEqual(crm.call('crm.update_company', { org: 'o', company_id: 'A', name: 'A' }), { ok: false, error: 'NOT_FOUND' });
  assert.deepEqual(crm.module.snapshot().orgs, []);
});

test('crm.update_company: CONFLICT on another company domain', () => {
  const crm = newCrm();
  crm.call('crm.create_company', { org: 'o', company_id: 'A', name: 'A', domain: 'a.com' });
  crm.call('crm.create_company', { org: 'o', company_id: 'B', name: 'B', domain: 'b.com' });
  const dirty = crm.dirtyCount();
  assert.equal(crm.call('crm.update_company', { org: 'o', company_id: 'B', name: 'Renamed', domain: 'A.com' }).error, 'CONFLICT');
  assert.equal(crm.dirtyCount(), dirty);
  assert.equal(crm.call('crm.update_company', { org: 'o', company_id: 'B', domain: 'www.b.com' }).company.name, 'B');
});
