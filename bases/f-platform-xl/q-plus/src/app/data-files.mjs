/**
 * Fichiers d'état dans BENCH_DATA_DIR : lecture JSON, écriture atomique
 * (fichier temporaire puis renommage), journal en lignes JSON.
 */
import fs from 'node:fs'
import path from 'node:path'

/**
 * Crée le répertoire (et ses parents) s'il n'existe pas.
 * @param {string} directory
 */
export function ensureDirectory(directory) {
  fs.mkdirSync(directory, { recursive: true })
}

/**
 * Contenu JSON d'un fichier, ou undefined s'il n'existe pas.
 * @param {string} file
 */
export function readJsonFile(file) {
  if (!fs.existsSync(file)) return undefined
  return JSON.parse(fs.readFileSync(file, 'utf8'))
}

/**
 * Écrit `value` en JSON de façon atomique.
 * @param {string} file
 * @param {unknown} value
 */
export function writeJsonAtomically(file, value) {
  ensureDirectory(path.dirname(file))
  const temporary = `${file}.tmp`
  fs.writeFileSync(temporary, JSON.stringify(value))
  fs.renameSync(temporary, file)
}

/**
 * Ajoute une ligne JSON à la fin d'un journal.
 * @param {string} file
 * @param {unknown} value
 */
export function appendJsonLine(file, value) {
  fs.appendFileSync(file, `${JSON.stringify(value)}\n`)
}

/**
 * Entrées d'un journal en lignes JSON (vide s'il n'existe pas). Une
 * dernière ligne tronquée (arrêt brutal) est ignorée.
 * @param {string} file
 * @returns {unknown[]}
 */
export function readJsonLines(file) {
  if (!fs.existsSync(file)) return []
  const lines = fs.readFileSync(file, 'utf8').split('\n').filter((line) => line.length > 0)
  const entries = []
  for (const line of lines) {
    try {
      entries.push(JSON.parse(line))
    } catch {
      break
    }
  }
  return entries
}

/**
 * Vide un journal.
 * @param {string} file
 */
export function truncateFile(file) {
  fs.writeFileSync(file, '')
}
