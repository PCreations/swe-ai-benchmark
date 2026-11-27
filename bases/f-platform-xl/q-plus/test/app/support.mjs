// Outils des tests de l'application : répertoires temporaires, lancement du processus.
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..')

export function temporaryDirectory() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'plateforme-'))
}

/**
 * Lance `node candidate.mjs`, envoie les requêtes puis ferme l'entrée ;
 * rend les lignes JSON de la sortie.
 */
export function runCandidate(dataDir, requests, env = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, ['candidate.mjs'], { cwd: ROOT, env: { ...process.env, BENCH_DATA_DIR: dataDir, ...env } })
    let output = ''
    let errors = ''
    child.stdout.on('data', (chunk) => { output += chunk })
    child.stderr.on('data', (chunk) => { errors += chunk })
    child.on('error', reject)
    child.on('close', (code) => {
      if (code !== 0) return reject(new Error(`exit ${code}: ${errors}`))
      resolve(output.trim().split('\n').map((line) => JSON.parse(line)))
    })
    child.stdin.end(requests.map((request) => (typeof request === 'string' ? request : JSON.stringify(request))).join('\n') + '\n')
  })
}

/** Requête du protocole. */
export function request(id, op, args, envelope = {}) {
  return { id, period: 'P12', at: '2047-01-02T09:00:00Z', op, args, ...envelope }
}
