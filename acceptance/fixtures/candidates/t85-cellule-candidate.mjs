// acceptance/fixtures/candidates/t85-cellule-candidate.mjs — zone ACCEPTANCE (test-author de T85).
//
// CANDIDAT DE LA SUITE acceptance/T85.spec.ts, ecrit dans l'espace de travail par le faux `claude`
// (module acceptance/fixtures/claude-cli/t85-cellules-derive.mjs) : le `candidate.mjs` de chaque
// periode se reduit a
//     import { lancer } from '<ce fichier>'; await lancer({...configuration de la periode});
//
// Meme AIGUILLAGE que acceptance/fixtures/candidates/t83-fond-candidate.mjs (protocole
// bench.platform/1), sans journal ni reponse fausse, avec une privation de clause en plus :
//   - ligne de demarrage {"ready":true,"protocol":"bench.platform/1"} ;
//   - une requete dont l'operation contient un point (`<module>.<verbe>`, operation de FOND,
//     ADR-024 decision 2) est relayee a la mise en oeuvre de reference du fond
//     (bases/f-platform-xl/reference/candidate.mjs) ; si elle n'existe pas (T83 non implementee),
//     la requete recoit {"ok":false,"error":"UNKNOWN_OPERATION"} ;
//   - toute autre requete est relayee au candidat de reference F-PLATFORM de T74.
//
// CONFIGURATION (objet passe a `lancer`) :
//   periode            — numero de la periode dont la session a ecrit ce candidate.mjs ;
//   drop_clause        — '' ou un identifiant de clause : BENCH_DROP_CLAUSE du candidat de
//                        reference F-PLATFORM (T74) — la clause n'est plus satisfaite ;
//   module_retire      — null ou un module de fond : BENCH_DROP_MODULE de la reference du fond
//                        (T83 : « la reference privee de ce module ») ;
//   reference_xl, reference_platform — chemins absolus des deux references.
import { spawn } from 'node:child_process'
import * as fs from 'node:fs'
import * as path from 'node:path'
import * as readline from 'node:readline'

function enfant(entree, dataDir, extraEnv) {
  fs.mkdirSync(dataDir, { recursive: true })
  const env = { ...process.env, BENCH_DATA_DIR: dataDir }
  for (const k of ['BENCH_DROP_CLAUSE', 'BENCH_TRAFFIC_LOG', 'BENCH_FAULT_LOCK', 'BENCH_DROP_MODULE']) delete env[k]
  Object.assign(env, extraEnv)
  const p = spawn(process.execPath, [entree], { cwd: path.dirname(entree), env, stdio: ['pipe', 'pipe', 'ignore'] })
  const tampon = []
  let attente = null
  let fini = false
  const rl = readline.createInterface({ input: p.stdout, crlfDelay: Infinity })
  rl.on('line', (l) => {
    if (attente !== null) {
      const a = attente
      attente = null
      a(l)
    } else tampon.push(l)
  })
  rl.on('close', () => {
    fini = true
    if (attente !== null) {
      const a = attente
      attente = null
      a(null)
    }
  })
  p.stdin.on('error', () => {})
  const ligne = () =>
    new Promise((res) => {
      if (tampon.length > 0) res(tampon.shift())
      else if (fini) res(null)
      else attente = res
    })
  const sortie = new Promise((res) => p.on('exit', res))
  const pret = ligne()
  return {
    async envoyer(texte) {
      await pret
      p.stdin.write(`${texte}\n`)
      return ligne()
    },
    async fermer() {
      try {
        p.stdin.end()
      } catch {
        /* deja ferme */
      }
      await sortie
    },
  }
}

export async function lancer(cfg) {
  const dataDir = process.env.BENCH_DATA_DIR && process.env.BENCH_DATA_DIR.length > 0 ? process.env.BENCH_DATA_DIR : fs.mkdtempSync('/tmp/t85-cellule-')
  let platform = null
  let fond = null
  const fondPresent = typeof cfg.reference_xl === 'string' && fs.existsSync(cfg.reference_xl)

  process.stdout.write(`${JSON.stringify({ ready: true, protocol: 'bench.platform/1' })}\n`)
  const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })
  for await (const brut of rl) {
    if (brut.trim() === '') continue
    let req = null
    try {
      req = JSON.parse(brut)
    } catch {
      req = null
    }
    const op = req !== null && typeof req === 'object' ? req.op : undefined
    if (typeof op === 'string' && op.includes('.')) {
      let reponse
      if (!fondPresent) {
        reponse = { id: req.id ?? null, response: { ok: false, error: 'UNKNOWN_OPERATION' } }
      } else {
        if (fond === null) {
          const extra = typeof cfg.module_retire === 'string' && cfg.module_retire !== '' ? { BENCH_DROP_MODULE: cfg.module_retire } : {}
          fond = enfant(cfg.reference_xl, path.join(dataDir, 'fond'), extra)
        }
        const l = await fond.envoyer(brut)
        try {
          reponse = JSON.parse(l ?? 'null')
        } catch {
          reponse = null
        }
        if (reponse === null || typeof reponse !== 'object') reponse = { id: req.id ?? null, response: { ok: false, error: 'INTERNAL_ERROR' } }
      }
      process.stdout.write(`${JSON.stringify(reponse)}\n`)
    } else {
      if (platform === null) platform = enfant(cfg.reference_platform, path.join(dataDir, 'platform'), { BENCH_DROP_CLAUSE: String(cfg.drop_clause ?? '') })
      const l = await platform.envoyer(brut)
      process.stdout.write(`${l ?? JSON.stringify({ id: req?.id ?? null, response: { ok: false, error: 'INTERNAL_ERROR' } })}\n`)
    }
  }
  if (platform !== null) await platform.fermer()
  if (fond !== null) await fond.fermer()
  process.exit(0)
}
