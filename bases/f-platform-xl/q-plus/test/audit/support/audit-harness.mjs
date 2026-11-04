import { createModule } from '../../../src/modules/audit/index.mjs';

export const ZERO = '0'.repeat(64);
export const HASH1 = '65994ea3e477b5c3870294579bc822eed76e4600f09731bc687411e07101a99b';
export const HASH2 = 'ca18fae404b5ec9bdf46180adf6b5d997d18242abb408f71d1cc1b95e1a05c3b';

export function createAuditHarness(initialState) {
  const counters = { dirty: 0 };
  const module = createModule({
    initialState,
    markDirty() { counters.dirty += 1; },
    resolveModule(id) { throw new Error(`audit has no dependency (asked ${id})`); },
  });
  const call = (verb, args, at = '2026-01-12T00:00:00Z') => {
    const op = `audit.${verb}`;
    return module.handlers[op](args, { id: 'req', period: null, at, op, args });
  };
  const restart = () => createAuditHarness(JSON.parse(JSON.stringify(module.snapshot())));
  return { module, call, counters, restart };
}

export const EVENT1 = { org: 'acme', actor: 'alice', action: 'user.login', target_type: 'user', target_id: 'u-1' };
export const EVENT2 = {
  org: 'acme', actor: 'alice', action: 'invoice.update', target_type: 'invoice', target_id: 'F-12',
  severity: 'warning', event_id: 'ev-1', data: { total: 120050, note: 'ligne\t"1"', paid: false, ref: null },
};
export const EVENT3 = { org: 'acme', actor: 'bob', action: 'user', target_type: 'user', target_id: 'u-2', severity: 'notice' };
export const EVENT4 = { org: 'acme', actor: 'svc:batch', action: 'username.change', target_type: 'user', target_id: 'u-1', severity: 'critical', event_id: 'ev-4' };

/** Events 1 to 4 of the documentation: two on 2026-01-10, two on 2026-01-11. */
export function seedFourEvents(h) {
  const steps = [
    [EVENT1, '2026-01-10T08:00:00Z'],
    [EVENT2, '2026-01-10T08:05:00Z'],
    [EVENT3, '2026-01-11T09:00:00Z'],
    [EVENT4, '2026-01-11T10:00:00Z'],
  ];
  for (const [args, at] of steps) {
    const r = h.call('append', args, at);
    if (!r.ok) throw new Error(`seed failed: ${r.error}`);
  }
  return h;
}
