/**
 * Hébergement du cœur F-PLATFORM et de sa persistance dans BENCH_DATA_DIR.
 *
 * core/snapshot.json : dernier instantané ; core/journal.ndjson : requêtes
 * d'écriture traitées depuis. Au démarrage, l'instantané est relu, le
 * journal rejoué (le cœur est déterministe : `at` est sa seule horloge),
 * puis un nouvel instantané remplace le journal.
 */
import path from 'node:path'
import { createCore } from '../core/index.mjs'
import {
  appendJsonLine,
  ensureDirectory,
  readJsonFile,
  readJsonLines,
  truncateFile,
  writeJsonAtomically,
} from './data-files.mjs'

/**
 * Champs d'une requête nécessaires à son rejeu.
 * @param {Record<string, unknown>} request
 */
function replayableRequest({ op, args, at, tenant, actor }) {
  return { op, args, at, tenant, actor }
}

/**
 * Cœur persistant.
 * @param {string} dataDir
 * @returns {{ handle: (request: Record<string, unknown>) => object }}
 */
export function createCoreHost(dataDir) {
  const directory = path.join(dataDir, 'core')
  ensureDirectory(directory)
  const snapshotFile = path.join(directory, 'snapshot.json')
  const journalFile = path.join(directory, 'journal.ndjson')
  let dirty = false
  const core = createCore({ initialState: readJsonFile(snapshotFile), markDirty: () => { dirty = true } })
  const journal = readJsonLines(journalFile)
  for (const request of journal) core.handle(request)
  if (journal.length > 0) writeJsonAtomically(snapshotFile, core.snapshot())
  truncateFile(journalFile)
  return {
    handle(request) {
      dirty = false
      const response = core.handle(request)
      if (dirty) appendJsonLine(journalFile, replayableRequest(request))
      return response
    },
  }
}
