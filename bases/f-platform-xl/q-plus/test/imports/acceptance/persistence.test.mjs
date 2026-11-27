import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { newImportsWorld, prepareCategoryImport, reloadImportsWorld } from '../imports-harness.mjs';

describe('imports persistence (doc §7.5)', () => {
  it('a reloaded module answers exactly as the original', () => {
    const original = newImportsWorld();
    prepareCategoryImport(original);
    original.call('validate', { org: 'acme', import_id: 'IMP-1', mapping_id: 'M-CAT' });
    original.call('upload', { org: '__proto__', import_id: 'constructor', target: 'items', content: 'a\n1' });
    assert.ok(original.dirty() >= 3);
    const reloaded = reloadImportsWorld(original);
    for (const [verb, args] of [
      ['get_import', { org: 'acme', import_id: 'IMP-1' }],
      ['preview', { org: 'acme', import_id: 'IMP-1', limit: 50 }],
      ['errors', { org: 'acme', import_id: 'IMP-1' }],
      ['list_mappings', { org: 'acme' }],
      ['list_imports', { org: '__proto__' }],
    ]) {
      assert.deepEqual(reloaded.call(verb, args), original.call(verb, args));
    }
    const applyReloaded = reloaded.call('apply', { org: 'acme', import_id: 'IMP-1', mode: 'partial' });
    const applyOriginal = original.call('apply', { org: 'acme', import_id: 'IMP-1', mode: 'partial' });
    assert.deepEqual(applyReloaded, applyOriginal);
    assert.deepEqual(reloaded.inv('list_categories', { org: 'acme' }), original.inv('list_categories', { org: 'acme' }));
  });

  it('starts empty without initial state', () => {
    const world = newImportsWorld();
    assert.deepEqual(world.imports.snapshot(), { version: 1, organizations: [] });
    assert.deepEqual(world.imports.api, {});
    assert.equal(world.imports.id, 'imports');
  });
});
