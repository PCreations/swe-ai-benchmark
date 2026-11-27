import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, line, seedAccounts } from '../support/ledger-harness.mjs';

const AT = '2026-03-02T10:00:00Z';
const E1 = {
  org: 'acme', entry_id: 'E1', date: '2026-01-05', memo: 'Apport, initial',
  lines: [line('512', 'debit', 1000000), line('101', 'credit', 1000000)], post: true,
};

function ready() {
  const h = createHarness();
  seedAccounts(h);
  return h;
}

test('create_entry: documented posted example', () => {
  const h = ready();
  assert.deepEqual(h.call('create_entry', E1, AT), {
    ok: true,
    entry: {
      entry_id: 'E1', status: 'posted', number: 1, date: '2026-01-05', period: '2026-01', memo: 'Apport, initial',
      lines: [
        { line: 1, account: '512', side: 'debit', amount: 1000000, label: '' },
        { line: 2, account: '101', side: 'credit', amount: 1000000, label: '' },
      ],
      debit_total: 1000000, credit_total: 1000000, balanced: true,
      created_at: AT, updated_at: AT, posted_at: AT, reverses: null, reversed_by: null,
    },
  });
});

test('create_entry: unbalanced draft is accepted', () => {
  const h = ready();
  const r = h.call('create_entry', {
    org: 'acme', entry_id: 'E3', date: '2026-02-15',
    lines: [line('606', 'debit', 4500), line('401', 'credit', 4000)],
  }, AT);
  assert.equal(r.entry.status, 'draft');
  assert.equal(r.entry.number, null);
  assert.equal(r.entry.posted_at, null);
  assert.equal(r.entry.memo, '');
  assert.deepEqual([r.entry.debit_total, r.entry.credit_total, r.entry.balanced], [4500, 4000, false]);
});

test('create_entry: INVALID_ARGUMENT for malformed lines and fields', () => {
  const h = ready();
  const base = { org: 'acme', entry_id: 'X', date: '2026-02-01', lines: [line('512', 'debit', 1), line('101', 'credit', 1)] };
  const variants = [
    { ...base, entry_id: 'bad id' },
    { ...base, entry_id: 'x'.repeat(41) },
    { ...base, date: '2026-02-30' },
    { ...base, date: '1999-12-31' },
    { ...base, lines: [line('512', 'debit', 1)] },
    { ...base, lines: Array.from({ length: 51 }, () => line('512', 'debit', 1)) },
    { ...base, lines: 'nope' },
    { ...base, lines: [line('512', 'debit', 0), line('101', 'credit', 1)] },
    { ...base, lines: [line('512', 'debit', 100000000001), line('101', 'credit', 1)] },
    { ...base, lines: [line('512', 'debit', 1.5), line('101', 'credit', 1)] },
    { ...base, lines: [line('512', 'left', 1), line('101', 'credit', 1)] },
    { ...base, lines: [{ ...line('512', 'debit', 1), extra: true }, line('101', 'credit', 1)] },
    { ...base, lines: [line('512', 'debit', 1, 'x'.repeat(61)), line('101', 'credit', 1)] },
    { ...base, lines: [line('512', 'debit', 1, null), line('101', 'credit', 1)] },
    { ...base, memo: 'x'.repeat(141) },
    { ...base, memo: null },
    { ...base, post: 'yes' },
  ];
  for (const args of variants) {
    assert.equal(h.call('create_entry', args).error, 'INVALID_ARGUMENT', JSON.stringify(args).slice(0, 120));
  }
});

test('create_entry: ALREADY_EXISTS, NOT_FOUND then FAILED_PRECONDITION in documented order', () => {
  const h = ready();
  h.call('create_entry', E1);
  assert.equal(h.call('create_entry', { ...E1, lines: [line('999', 'debit', 1), line('101', 'credit', 1)] }).error, 'ALREADY_EXISTS');
  const unknown = { ...E1, entry_id: 'E9', date: '2025-12-01', lines: [line('999', 'debit', 1), line('101', 'credit', 1)] };
  h.call('close_period', { org: 'acme', period: '2026-01' });
  assert.equal(h.call('create_entry', unknown).error, 'NOT_FOUND');
  assert.equal(h.call('create_entry', { ...E1, entry_id: 'E9', date: '2026-01-31' }).error, 'FAILED_PRECONDITION');
});

test('create_entry: FAILED_PRECONDITION for archived account and unbalanced posting', () => {
  const h = ready();
  h.call('update_account', { org: 'acme', code: '606', status: 'archived' });
  const archived = { org: 'acme', entry_id: 'A', date: '2026-02-01', lines: [line('606', 'debit', 1), line('101', 'credit', 1)] };
  assert.equal(h.call('create_entry', archived).error, 'FAILED_PRECONDITION');
  const unbalanced = { org: 'acme', entry_id: 'U', date: '2026-02-01', post: true, lines: [line('512', 'debit', 2), line('101', 'credit', 1)] };
  assert.equal(h.call('create_entry', unbalanced).error, 'FAILED_PRECONDITION');
  assert.equal(h.call('get_entry', { org: 'acme', entry_id: 'U' }).error, 'NOT_FOUND');
  const sameAccount = { org: 'acme', entry_id: 'S', date: '2026-02-01', post: true, lines: [line('512', 'debit', 2), line('512', 'credit', 2)] };
  assert.equal(h.call('create_entry', sameAccount).entry.number, 1);
});

test('update_entry: replaces fields and always touches updated_at', () => {
  const h = ready();
  h.call('create_entry', { org: 'acme', entry_id: 'D', date: '2026-02-01', memo: 'm', lines: [line('512', 'debit', 1), line('101', 'credit', 2)] }, AT);
  const same = h.call('update_entry', { org: 'acme', entry_id: 'D', memo: 'm' }, '2026-03-03T00:00:00Z');
  assert.equal(same.entry.updated_at, '2026-03-03T00:00:00Z');
  const r = h.call('update_entry', {
    org: 'acme', entry_id: 'D', date: '2026-02-20', memo: ' new ',
    lines: [line('606', 'debit', 3, 'x'), line('401', 'credit', 3), line('401', 'credit', 1)],
  }, '2026-03-04T00:00:00Z');
  assert.equal(r.entry.date, '2026-02-20');
  assert.equal(r.entry.memo, 'new');
  assert.equal(r.entry.lines.length, 3);
  assert.equal(r.entry.lines[2].line, 3);
  assert.equal(r.entry.balanced, false);
  assert.equal(r.entry.created_at, AT);
});

test('update_entry: error codes in documented order', () => {
  const h = ready();
  h.call('create_entry', E1);
  h.call('create_entry', { org: 'acme', entry_id: 'D', date: '2026-02-01', lines: [line('512', 'debit', 1), line('101', 'credit', 1)] });
  h.call('update_account', { org: 'acme', code: '606', status: 'archived' });
  h.call('close_period', { org: 'acme', period: '2026-01' });
  assert.equal(h.call('update_entry', { org: 'acme', entry_id: 'D' }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('update_entry', { org: 'acme', entry_id: 'Z', memo: '' }).error, 'NOT_FOUND');
  assert.equal(h.call('update_entry', { org: 'acme', entry_id: 'E1', memo: '' }).error, 'FAILED_PRECONDITION');
  const unknownAndClosed = { org: 'acme', entry_id: 'D', date: '2026-01-10', lines: [line('999', 'debit', 1), line('101', 'credit', 1)] };
  assert.equal(h.call('update_entry', unknownAndClosed).error, 'NOT_FOUND');
  assert.equal(h.call('update_entry', { org: 'acme', entry_id: 'D', date: '2026-01-10' }).error, 'FAILED_PRECONDITION');
  const archived = { org: 'acme', entry_id: 'D', lines: [line('606', 'debit', 1), line('101', 'credit', 1)] };
  assert.equal(h.call('update_entry', archived).error, 'FAILED_PRECONDITION');
});

test('post_entry: numbers validations in chronological order', () => {
  const h = ready();
  h.call('create_entry', { org: 'acme', entry_id: 'B', date: '2026-02-01', lines: [line('512', 'debit', 1), line('101', 'credit', 1)] });
  h.call('create_entry', { ...E1, date: '2026-02-28' });
  const r = h.call('post_entry', { org: 'acme', entry_id: 'B' }, '2026-03-05T08:00:00Z');
  assert.deepEqual([r.entry.status, r.entry.number, r.entry.posted_at, r.entry.updated_at],
    ['posted', 2, '2026-03-05T08:00:00Z', '2026-03-05T08:00:00Z']);
});

test('post_entry: INVALID_ARGUMENT, NOT_FOUND, CONFLICT, FAILED_PRECONDITION', () => {
  const h = ready();
  h.call('create_entry', E1);
  h.call('create_entry', { org: 'acme', entry_id: 'U', date: '2026-02-01', lines: [line('512', 'debit', 2), line('101', 'credit', 1)] });
  assert.equal(h.call('post_entry', { org: 'acme' }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('post_entry', { org: 'acme', entry_id: 'Q' }).error, 'NOT_FOUND');
  assert.equal(h.call('post_entry', { org: 'acme', entry_id: 'E1' }).error, 'CONFLICT');
  assert.equal(h.call('post_entry', { org: 'acme', entry_id: 'U' }).error, 'FAILED_PRECONDITION');
  assert.equal(h.call('status', { org: 'acme' }).next_number, 2);
});

test('delete_entry: removes a draft and frees its identifier', () => {
  const h = ready();
  const draft = { org: 'acme', entry_id: 'D', date: '2026-02-01', lines: [line('512', 'debit', 1), line('101', 'credit', 1)] };
  h.call('create_entry', draft);
  assert.deepEqual(h.call('delete_entry', { org: 'acme', entry_id: 'D' }), { ok: true, entry_id: 'D', deleted: true });
  assert.equal(h.call('get_entry', { org: 'acme', entry_id: 'D' }).error, 'NOT_FOUND');
  assert.equal(h.call('create_entry', draft).ok, true);
});

test('delete_entry: INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION', () => {
  const h = ready();
  h.call('create_entry', E1);
  assert.equal(h.call('delete_entry', { org: 'acme', entry_id: 'D', x: 1 }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('delete_entry', { org: 'acme', entry_id: 'D' }).error, 'NOT_FOUND');
  assert.equal(h.call('delete_entry', { org: 'acme', entry_id: 'E1' }).error, 'FAILED_PRECONDITION');
});

test('get_entry: returns the view; INVALID_ARGUMENT and NOT_FOUND', () => {
  const h = ready();
  const created = h.call('create_entry', E1);
  assert.deepEqual(h.call('get_entry', { org: 'acme', entry_id: 'E1' }), created);
  assert.equal(h.call('get_entry', { org: 'acme', entry_id: 'e1' }).error, 'NOT_FOUND');
  assert.equal(h.call('get_entry', { org: 'acme', entry_id: '' }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('get_entry', { org: 'other', entry_id: 'E1' }).error, 'NOT_FOUND');
});

test('entry identifiers such as __proto__ are ordinary keys', () => {
  const h = ready();
  const r = h.call('create_entry', { ...E1, entry_id: '__proto__' });
  assert.equal(r.ok, true);
  assert.equal(h.restart().call('get_entry', { org: 'acme', entry_id: '__proto__' }).entry.number, 1);
});
