import { createModule } from '../../../src/modules/ledger/index.mjs';

export const DEFAULT_AT = '2026-03-02T10:00:00Z';

export function createHarness(initialState) {
  const counters = { dirty: 0 };
  const module = createModule({
    initialState,
    markDirty() { counters.dirty += 1; },
    resolveModule(id) { throw new Error(`ledger has no dependency (asked ${id})`); },
  });
  const call = (verb, args, at = DEFAULT_AT) => {
    const op = `ledger.${verb}`;
    return module.handlers[op](args, { id: 'req', period: null, at, op, args });
  };
  const restart = () => createHarness(JSON.parse(JSON.stringify(module.snapshot())));
  return { module, call, counters, restart };
}

export function line(account, side, amount, label) {
  return label === undefined ? { account, side, amount } : { account, side, amount, label };
}

export const DOC_ACCOUNTS = [
  ['101', 'Capital', 'equity'],
  ['401', 'Fournisseurs', 'liability'],
  ['512', 'Banque', 'asset'],
  ['606', 'Achats non stockés', 'expense'],
  ['706', 'Prestations de services', 'revenue'],
];

export function seedAccounts(h, org = 'acme') {
  for (const [code, name, type] of DOC_ACCOUNTS) {
    const r = h.call('create_account', { org, code, name, type }, '2026-03-01T09:00:00Z');
    if (!r.ok) throw new Error(`seed failed: ${r.error}`);
  }
}

/** Builds the scenario of the documentation examples: E1, E2, E3 posted, R2 reversal of E2. */
export function seedDocScenario(h, org = 'acme') {
  seedAccounts(h, org);
  const ok = (r) => { if (!r.ok) throw new Error(`scenario failed: ${r.error}`); return r; };
  ok(h.call('create_entry', {
    org, entry_id: 'E1', date: '2026-01-05', memo: 'Apport, initial', post: true,
    lines: [line('512', 'debit', 1000000), line('101', 'credit', 1000000)],
  }, '2026-03-02T10:00:00Z'));
  ok(h.call('create_entry', {
    org, entry_id: 'E2', date: '2026-02-10', memo: 'Facture "F-12"', post: true,
    lines: [line('512', 'debit', 120050, 'Client Durand'), line('706', 'credit', 120050)],
  }, '2026-03-02T10:00:05Z'));
  ok(h.call('create_entry', {
    org, entry_id: 'E3', date: '2026-02-15',
    lines: [line('606', 'debit', 4500), line('401', 'credit', 4000)],
  }, '2026-03-02T10:00:10Z'));
  ok(h.call('close_period', { org, period: '2026-01' }, '2026-03-02T10:00:11Z'));
  ok(h.call('update_entry', {
    org, entry_id: 'E3', lines: [line('606', 'debit', 4500), line('401', 'credit', 4500)],
  }, '2026-03-02T10:00:12Z'));
  ok(h.call('post_entry', { org, entry_id: 'E3' }, '2026-03-02T10:00:13Z'));
  ok(h.call('reverse_entry', { org, entry_id: 'E2', reversal_id: 'R2' }, '2026-03-02T10:00:14Z'));
  return h;
}
