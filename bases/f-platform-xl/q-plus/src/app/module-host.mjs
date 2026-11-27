/**
 * Hébergement des modules de fond : instanciation dans l'ordre des
 * dépendances, aiguillage '<id>.<verbe>', persistance de chaque module
 * dans BENCH_DATA_DIR/modules/<id>.json après toute requête qui l'a
 * marqué modifié.
 */
import path from 'node:path'
import { readJsonFile, writeJsonAtomically } from './data-files.mjs'
import { orderByDependencies } from './module-catalog.mjs'

/** Réponse d'une opération de fond inconnue. */
export const UNKNOWN_OPERATION = Object.freeze({ ok: false, error: 'UNKNOWN_OPERATION' })

/**
 * Instancie un module avec son état relu.
 * @param {import('./module-registry.mjs').ModuleRegistration} registration
 * @param {string} file
 * @param {Map<string, { module: any, dirty: boolean }>} loaded modules déjà instanciés
 */
function instantiateModule(registration, file, loaded) {
  const slot = { module: undefined, dirty: false }
  slot.module = registration.createModule({
    initialState: readJsonFile(file),
    markDirty: () => { slot.dirty = true },
    resolveModule: (otherId) => loaded.get(otherId)?.module.api,
  })
  return slot
}

/**
 * Gestionnaire d'une opération du module, ou undefined (verbe inconnu).
 * @param {import('./module-registry.mjs').BackgroundModule} module
 * @param {string} op
 */
function findHandler(module, op) {
  return Object.hasOwn(module.handlers, op) ? module.handlers[op] : undefined
}

/**
 * Modules instanciés, par identifiant.
 * @param {string} dataDir
 * @param {readonly import('./module-registry.mjs').ModuleRegistration[]} registrations
 */
export function createModuleHost(dataDir, registrations) {
  const fileOf = (id) => path.join(dataDir, 'modules', `${id}.json`)
  const loaded = new Map()
  for (const registration of orderByDependencies([...registrations])) {
    loaded.set(registration.id, instantiateModule(registration, fileOf(registration.id), loaded))
  }
  return {
    /** @param {{ op: string, args?: unknown }} request */
    handle(request) {
      const entry = loaded.get(request.op.slice(0, request.op.indexOf('.')))
      const handler = entry ? findHandler(entry.module, request.op) : undefined
      if (!handler) return { ...UNKNOWN_OPERATION }
      entry.dirty = false
      const response = handler(request.args ?? {}, request)
      if (entry.dirty) writeJsonAtomically(fileOf(entry.module.id), entry.module.snapshot())
      return response
    },
  }
}
