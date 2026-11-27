import { createModule as createInventory } from '../../src/modules/inventory/index.mjs';
import { createModule as createImports } from '../../src/modules/imports/index.mjs';

/**
 * Test harness: a real inventory module and an imports module wired to it
 * through `resolveModule`, as the application does.
 */

/**
 * @param {{ inventoryState?: object, importsState?: object }} [states]
 */
export function newImportsWorld(states = {}) {
  const inventory = createInventory({ initialState: states.inventoryState, markDirty() {}, resolveModule() {} });
  let dirty = 0;
  const imports = createImports({
    initialState: states.importsState,
    markDirty() {
      dirty += 1;
    },
    resolveModule: (id) => {
      if (id !== 'inventory') {
        throw new Error(`unexpected dependency ${id}`);
      }
      return inventory.api;
    },
  });
  const request = (op, args, at) => ({ id: 'r', period: 1, at, op, args });
  const call = (verb, args, at = '2026-02-01T10:00:00Z') => imports.handlers[`imports.${verb}`](args, request(`imports.${verb}`, args, at));
  const inv = (verb, args, at = '2026-02-01T10:00:00Z') => inventory.handlers[`inventory.${verb}`](args, request(`inventory.${verb}`, args, at));
  return { inventory, imports, call, inv, dirty: () => dirty };
}

/**
 * Reloads both modules from their snapshots.
 * @param {ReturnType<typeof newImportsWorld>} world
 */
export function reloadImportsWorld(world) {
  return newImportsWorld({
    inventoryState: JSON.parse(JSON.stringify(world.inventory.snapshot())),
    importsState: JSON.parse(JSON.stringify(world.imports.snapshot())),
  });
}

/** Category file of the documentation (BOM, `;`, quoted `;`, CRLF). */
export const CATEGORY_CSV =
  '﻿code;libellé;parent;méthode;durée\r\nIT;Informatique;;Declining;60\r\nIT-LAP;"Portables; légers";IT;linear;36\r\n' +
  'FURN;Mobilier;;;120\r\nBAD;;;linear;abc\r\nIT;Doublon;;;\r\n';

/** Mapping `M-CAT` of the documentation. */
export const CATEGORY_MAPPING = Object.freeze({
  org: 'acme',
  mapping_id: 'M-CAT',
  target: 'categories',
  columns: [
    { source: 'code', field: 'category_id' },
    { source: 'Libellé', field: 'name' },
    { source: 'parent', field: 'parent_id' },
    { source: 'méthode', field: 'method' },
    { source: '#5', field: 'useful_life_months' },
  ],
});

/** Mapping `M-ITEM` of the documentation. */
export const ITEM_MAPPING = Object.freeze({
  org: 'acme',
  mapping_id: 'M-ITEM',
  target: 'items',
  columns: [
    { source: 'item_id', field: 'item_id' },
    { source: 'name', field: 'name' },
    { source: 'category', field: 'category_id' },
    { source: 'cost', field: 'cost' },
    { source: 'acquired', field: 'in_service_date' },
    { source: 'qty', field: 'quantity' },
    { source: 'where', field: 'location' },
    { source: 'serial', field: 'serial' },
  ],
  defaults: [{ field: 'quantity', value: '1' }],
  date_format: 'dmy',
});

/** Item file of the documentation (LF line ends). */
export const ITEM_CSV = [
  'item_id,name,category,cost,acquired,qty,where,serial',
  'EQ-1,Serveur,IT,"12,000.00",15/03/2025,1,dc1,SN-1',
  'EQ-2,"Chaise ""confort""",FURN,2 500.5,31/01/2024,20,HQ,',
  'EQ-3,Portable,NOPE,1800,01/01/2026,1,HQ,',
  'EQ-4,Écran,IT,99.999,32/01/2026,,HQ,',
  'EQ-5,Clavier,IT-LAP,49.90,02/01/2026,3,HQ,sn-1',
  'EQ-6,Souris',
  '',
].join('\n');

/**
 * Uploads IMP-1 and creates M-CAT.
 * @param {ReturnType<typeof newImportsWorld>} world
 */
export function prepareCategoryImport(world) {
  world.call('upload', { org: 'acme', import_id: 'IMP-1', target: 'categories', content: CATEGORY_CSV }, '2026-02-01T10:04:00Z');
  world.call('create_mapping', CATEGORY_MAPPING, '2026-02-01T10:01:00Z');
}
