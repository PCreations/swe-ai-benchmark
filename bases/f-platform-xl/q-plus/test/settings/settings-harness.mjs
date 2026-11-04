import { createModule } from '../../src/modules/settings/index.mjs';

/**
 * Test harness: a module instance plus a `call` helper that fabricates the
 * request envelope with a monotonic clock.
 */
export function createHarness(initialState) {
  let dirty = 0;
  let tick = 0;
  const module = createModule({ initialState, markDirty() { dirty += 1; }, resolveModule() { return undefined; } });
  const call = (op, args, at) => {
    tick += 1;
    const stamp = at ?? `2026-05-01T08:${String(Math.floor(tick / 60) % 60).padStart(2, '0')}:${String(tick % 60).padStart(2, '0')}Z`;
    return module.handlers[op](args, { id: `r${tick}`, period: 'p', at: stamp, op, args });
  };
  return { module, call, dirtyCount: () => dirty };
}

/** Reloads a module from the snapshot of another, as the host would. */
export function reload(harness) {
  return createHarness(JSON.parse(JSON.stringify(harness.module.snapshot())));
}

/** Seeds the three definitions of the documentation (§7.1). */
export function seedDocumentation(call) {
  call('settings.define', { org: 'acme', key: 'booking.max_days', type: 'int', default: 30, constraints: { min: 1, max: 365 }, description: 'Horizon', actor: 'admin' }, '2026-05-01T08:00:00Z');
  call('settings.define', { org: 'acme', key: 'ui.theme', type: 'enum', default: 'light', constraints: { values: ['light', 'dark', 'auto'] }, scopes: ['user', 'org'], actor: 'admin' });
  call('settings.define', { org: 'acme', key: 'mail.cc', type: 'string_list', default: ['z@x.fr', 'a@x.fr'], actor: 'admin' });
}

/** Seeds the flag of §7.11. */
export function seedFlag(call) {
  return call('settings.define_flag', { org: 'acme', flag: 'new_checkout', enabled: true, rollout_bp: 2500, allow: ['u2', 'u1'], deny: ['u3'], actor: 'admin' }, '2026-05-01T08:06:00Z');
}

export const INVALID = { ok: false, error: 'INVALID_ARGUMENT' };
export const NOT_FOUND = { ok: false, error: 'NOT_FOUND' };
export const CONFLICT = { ok: false, error: 'CONFLICT' };
export const FAILED = { ok: false, error: 'FAILED_PRECONDITION' };
export const EXISTS = { ok: false, error: 'ALREADY_EXISTS' };
export const EXHAUSTED = { ok: false, error: 'RESOURCE_EXHAUSTED' };
export const OUT_OF_RANGE = { ok: false, error: 'OUT_OF_RANGE' };
