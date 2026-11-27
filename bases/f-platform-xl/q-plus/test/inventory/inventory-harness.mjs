import { createModule } from '../../src/modules/inventory/index.mjs';

/**
 * Test harness for the inventory module: a fresh module plus a `call`
 * helper that dispatches `inventory.<verb>` with an explicit instant.
 */

/**
 * @param {object} [initialState]
 * @returns {{ module: object, call: (verb: string, args: unknown, at?: string) => object, dirty: () => number }}
 */
export function newInventory(initialState) {
  let dirtyCount = 0;
  const module = createModule({
    initialState,
    markDirty() {
      dirtyCount += 1;
    },
    resolveModule() {
      throw new Error('inventory has no dependency');
    },
  });
  const call = (verb, args, at = '2026-01-10T10:00:00Z') =>
    module.handlers[`inventory.${verb}`](args, { id: 'r', period: 1, at, op: `inventory.${verb}`, args });
  return { module, call, dirty: () => dirtyCount };
}

/**
 * Reloads a module from the snapshot of another (persistence check).
 * @param {{ module: object }} harness
 * @returns {ReturnType<typeof newInventory>}
 */
export function reloadInventory(harness) {
  return newInventory(JSON.parse(JSON.stringify(harness.module.snapshot())));
}

/**
 * Seeds the reference organisation of the documentation examples:
 * categories IT (declining 60) and FURN (linear 120), item EQ-1
 * (1 200 000 c, DC1) and EQ-2 (250 000 c, 20 at HQ).
 * @param {ReturnType<typeof newInventory>} harness
 */
export function seedAcme(harness) {
  const { call } = harness;
  call('create_category', { org: 'acme', category_id: 'IT', name: 'Informatique', method: 'declining', useful_life_months: 60 }, '2026-01-05T09:00:00Z');
  call('create_category', { org: 'acme', category_id: 'FURN', name: 'Mobilier', useful_life_months: 120 }, '2026-01-05T09:00:00Z');
  call('create_item', {
    org: 'acme', item_id: 'EQ-1', name: 'Serveur R740', category_id: 'IT', cost_cents: 1200000,
    in_service_date: '2025-03-15', location: 'dc1', serial: 'SN-001',
  });
  call('create_item', {
    org: 'acme', item_id: 'EQ-2', name: 'Chaise', category_id: 'FURN', cost_cents: 250000, salvage_cents: 10000,
    in_service_date: '2024-01-31', location: 'HQ', quantity: 20,
  });
}
