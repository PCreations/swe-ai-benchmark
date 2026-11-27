// Application : aiguillage et persistance des modules de fond, avec des modules factices.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { createModuleHost, UNKNOWN_OPERATION } from '../../src/app/module-host.mjs'
import { BACKGROUND_MODULES, declaredDependencies, orderByDependencies } from '../../src/app/module-catalog.mjs'
import { REGISTERED_MODULES } from '../../src/app/module-registry.mjs'
import { temporaryDirectory } from './support.mjs'

/** Module factice : un compteur, et une lecture du module dont il dépend. */
function counterModule(id, dependency) {
  return {
    id,
    createModule({ initialState, markDirty, resolveModule }) {
      const state = initialState ?? { count: 0 }
      return {
        id,
        handlers: {
          [`${id}.add`]: (args) => { state.count += args.by ?? 1; markDirty(); return { ok: true, count: state.count } },
          [`${id}.read`]: (args, request) => ({ ok: true, count: state.count, at: request.at }),
          [`${id}.peek`]: () => ({ ok: true, other: resolveModule(dependency)?.count() ?? null }),
        },
        snapshot: () => ({ ...state }),
        api: { count: () => state.count },
      }
    },
  }
}

test('aiguillage <id>.<verbe>, verbe ou module inconnu -> UNKNOWN_OPERATION', () => {
  const host = createModuleHost(temporaryDirectory(), [counterModule('inventory')])
  assert.deepEqual(host.handle({ op: 'inventory.add', args: { by: 2 } }), { ok: true, count: 2 })
  assert.deepEqual(host.handle({ op: 'inventory.read', at: '2047-01-01T00:00:00Z' }), { ok: true, count: 2, at: '2047-01-01T00:00:00Z' })
  assert.deepEqual(host.handle({ op: 'inventory.nope', args: {} }), UNKNOWN_OPERATION)
  assert.deepEqual(host.handle({ op: 'crm.add', args: {} }), UNKNOWN_OPERATION)
  assert.deepEqual(host.handle({ op: 'inventory.toString', args: {} }), UNKNOWN_OPERATION)
})

test('persistance : modules/<id>.json écrit après markDirty seulement, relu au démarrage', () => {
  const dataDir = temporaryDirectory()
  const file = path.join(dataDir, 'modules', 'inventory.json')
  const first = createModuleHost(dataDir, [counterModule('inventory')])
  first.handle({ op: 'inventory.read', args: {} })
  assert.equal(fs.existsSync(file), false)
  first.handle({ op: 'inventory.add', args: { by: 5 } })
  assert.deepEqual(JSON.parse(fs.readFileSync(file, 'utf8')), { count: 5 })
  const second = createModuleHost(dataDir, [counterModule('inventory')])
  assert.deepEqual(second.handle({ op: 'inventory.read', args: {} }).count, 5)
})

test('resolveModule rend l\'api d\'un module chargé avant, quel que soit l\'ordre du registre', () => {
  const host = createModuleHost(temporaryDirectory(), [counterModule('imports', 'inventory'), counterModule('inventory')])
  host.handle({ op: 'inventory.add', args: { by: 3 } })
  assert.deepEqual(host.handle({ op: 'imports.peek', args: {} }), { ok: true, other: 3 })
})

test('ordre des dépendances : imports après inventory ; reports après inventory, support, staff et ledger', () => {
  const ids = (list) => list.map((entry) => entry.id)
  const registrations = ['reports', 'imports', 'ledger', 'staff', 'support', 'inventory', 'zeta'].map((id) => ({ id }))
  const ordered = ids(orderByDependencies(registrations))
  assert.ok(ordered.indexOf('imports') > ordered.indexOf('inventory'))
  for (const dependency of ['inventory', 'support', 'staff', 'ledger']) assert.ok(ordered.indexOf('reports') > ordered.indexOf(dependency))
  assert.equal(ordered.at(-1), 'zeta')
  assert.deepEqual(ids(orderByDependencies([{ id: 'reports' }])), ['reports'])
  assert.deepEqual(declaredDependencies('unknown'), [])
  assert.equal(BACKGROUND_MODULES.length, 10)
  assert.ok(Array.isArray(REGISTERED_MODULES))
})
