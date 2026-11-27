import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, line, seedAccounts } from '../support/ledger-harness.mjs';

const AT = '2026-03-01T09:00:00Z';

test('create_account: documented example normalises the name', () => {
  const h = createHarness();
  const r = h.call('create_account', { org: 'acme', code: '512', name: '  Banque  ', type: 'asset' }, AT);
  assert.deepEqual(r, {
    ok: true,
    account: {
      code: '512', name: 'Banque', type: 'asset', normal: 'debit', status: 'active', balance: 0,
      created_at: AT, updated_at: AT,
    },
  });
  assert.equal(h.counters.dirty, 1);
});

test('create_account: INVALID_ARGUMENT on leading zero code and bad shapes', () => {
  const h = createHarness();
  assert.deepEqual(h.call('create_account', { org: 'acme', code: '0512', name: 'X', type: 'asset' }),
    { ok: false, error: 'INVALID_ARGUMENT' });
  const bad = [
    null, [], 'x',
    { org: 'acme', code: '512', name: 'X' },
    { org: 'acme', code: '512', name: 'X', type: 'asset', extra: 1 },
    { org: 'Acme', code: '512', name: 'X', type: 'asset' },
    { org: 'acme', code: '12', name: 'X', type: 'asset' },
    { org: 'acme', code: '512', name: '   ', type: 'asset' },
    { org: 'acme', code: '512', name: 'a\u0001b', type: 'asset' },
    { org: 'acme', code: '512', name: '\ud800', type: 'asset' },
    { org: 'acme', code: '512', name: 'x'.repeat(81), type: 'asset' },
    { org: 'acme', code: '512', name: 'X', type: 'income' },
  ];
  for (const args of bad) {
    assert.equal(h.call('create_account', args).error, 'INVALID_ARGUMENT', JSON.stringify(args));
  }
  assert.equal(h.counters.dirty, 0);
});

test('create_account: derives normal side per type and counts names in code points', () => {
  const h = createHarness();
  const expected = { asset: 'debit', expense: 'debit', liability: 'credit', equity: 'credit', revenue: 'credit' };
  let code = 100;
  for (const [type, normal] of Object.entries(expected)) {
    code += 1;
    const r = h.call('create_account', { org: 'o', code: String(code), name: '😀'.repeat(80), type });
    assert.equal(r.account.normal, normal);
  }
  const nfc = h.call('create_account', { org: 'o', code: '999', name: 'é', type: 'asset' });
  assert.equal(nfc.account.name, 'é');
});

test('create_account: ALREADY_EXISTS for an existing code, even archived', () => {
  const h = createHarness();
  h.call('create_account', { org: 'acme', code: '512', name: 'Banque', type: 'asset' });
  assert.equal(h.call('create_account', { org: 'acme', code: '512', name: 'B', type: 'asset' }).error, 'ALREADY_EXISTS');
  h.call('update_account', { org: 'acme', code: '512', status: 'archived' });
  assert.equal(h.call('create_account', { org: 'acme', code: '512', name: 'B', type: 'asset' }).error, 'ALREADY_EXISTS');
  assert.equal(h.call('create_account', { org: 'other', code: '512', name: 'B', type: 'asset' }).ok, true);
});

test('create_account: RESOURCE_EXHAUSTED beyond 500 accounts', () => {
  const h = createHarness();
  for (let i = 0; i < 500; i += 1) {
    assert.equal(h.call('create_account', { org: 'big', code: String(1000 + i), name: 'A', type: 'asset' }).ok, true);
  }
  assert.equal(h.call('create_account', { org: 'big', code: '9999', name: 'A', type: 'asset' }).error, 'RESOURCE_EXHAUSTED');
  assert.equal(h.call('create_account', { org: 'big', code: '1000', name: 'A', type: 'asset' }).error, 'ALREADY_EXISTS');
});

test('update_account: changes values, reports changed and touches updated_at only on change', () => {
  const h = createHarness();
  seedAccounts(h);
  const same = h.call('update_account', { org: 'acme', code: '512', name: ' Banque ' }, '2026-03-05T00:00:00Z');
  assert.equal(same.changed, false);
  assert.equal(same.account.updated_at, AT);
  const r = h.call('update_account', { org: 'acme', code: '512', name: 'Banque X', type: 'liability' }, '2026-03-05T00:00:00Z');
  assert.equal(r.ok, true);
  assert.equal(r.changed, true);
  assert.deepEqual([r.account.name, r.account.type, r.account.normal, r.account.updated_at],
    ['Banque X', 'liability', 'credit', '2026-03-05T00:00:00Z']);
});

test('update_account: INVALID_ARGUMENT without any optional field or with null', () => {
  const h = createHarness();
  seedAccounts(h);
  assert.equal(h.call('update_account', { org: 'acme', code: '512' }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('update_account', { org: 'acme', code: '512', name: null }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('update_account', { org: 'acme', code: '512', status: 'all' }).error, 'INVALID_ARGUMENT');
});

test('update_account: NOT_FOUND for an unknown account', () => {
  const h = createHarness();
  assert.equal(h.call('update_account', { org: 'acme', code: '512', name: 'X' }).error, 'NOT_FOUND');
});

test('update_account: FAILED_PRECONDITION when changing the type of a used account', () => {
  const h = createHarness();
  seedAccounts(h);
  h.call('create_entry', { org: 'acme', entry_id: 'D1', date: '2026-02-01', lines: [line('512', 'debit', 1), line('101', 'credit', 2)] });
  assert.equal(h.call('update_account', { org: 'acme', code: '512', type: 'expense' }).error, 'FAILED_PRECONDITION');
  assert.equal(h.call('update_account', { org: 'acme', code: '512', type: 'asset', name: 'Same type' }).ok, true);
});

test('update_account: archiving requires no draft and a zero balance; reactivation always allowed', () => {
  const h = createHarness();
  seedAccounts(h);
  h.call('create_entry', { org: 'acme', entry_id: 'D1', date: '2026-02-01', lines: [line('512', 'debit', 5), line('101', 'credit', 5)] });
  assert.equal(h.call('update_account', { org: 'acme', code: '512', status: 'archived' }).error, 'FAILED_PRECONDITION');
  h.call('post_entry', { org: 'acme', entry_id: 'D1' });
  assert.equal(h.call('update_account', { org: 'acme', code: '512', status: 'archived' }).error, 'FAILED_PRECONDITION');
  const archived = h.call('update_account', { org: 'acme', code: '606', status: 'archived' });
  assert.equal(archived.account.status, 'archived');
  assert.equal(h.call('update_account', { org: 'acme', code: '606', status: 'archived' }).changed, false);
  assert.equal(h.call('update_account', { org: 'acme', code: '606', status: 'active' }).changed, true);
});

test('list_accounts: filters by type and status, sorted by code points, with balances', () => {
  const h = createHarness();
  for (const code of ['411', '4010', '401']) {
    h.call('create_account', { org: 'acme', code, name: `C${code}`, type: 'liability' });
  }
  h.call('create_account', { org: 'acme', code: '512', name: 'Banque', type: 'asset' });
  h.call('update_account', { org: 'acme', code: '411', status: 'archived' });
  h.call('create_entry', { org: 'acme', entry_id: 'E', date: '2026-01-01', post: true, lines: [line('512', 'debit', 7), line('401', 'credit', 7)] });
  assert.deepEqual(h.call('list_accounts', { org: 'acme' }).accounts.map((a) => a.code), ['401', '4010', '411', '512']);
  assert.deepEqual(h.call('list_accounts', { org: 'acme', type: 'liability', status: 'active' }).accounts.map((a) => a.code), ['401', '4010']);
  assert.deepEqual(h.call('list_accounts', { org: 'acme', status: 'archived' }).accounts.map((a) => a.code), ['411']);
  assert.equal(h.call('list_accounts', { org: 'acme', type: 'asset' }).accounts[0].balance, 7);
  assert.deepEqual(h.call('list_accounts', { org: 'nobody' }), { ok: true, accounts: [] });
  assert.equal(h.call('list_accounts', { org: 'acme', status: 'gone' }).error, 'INVALID_ARGUMENT');
});
