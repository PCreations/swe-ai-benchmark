// acceptance/fixtures/candidates/t83-fond-candidate.mjs — zone ACCEPTANCE (test-author de T83).
//
// CANDIDAT DE LA SUITE acceptance/T83.spec.ts (A3, A4), ecrit dans l'espace de travail par le
// faux `claude` (module acceptance/fixtures/claude-cli/t83-fond-derive.mjs) : le `candidate.mjs`
// de chaque periode se reduit a
//     import { lancer } from '<ce fichier>'; await lancer({...configuration de la periode});
//
// CE QU'IL FAIT. Un AIGUILLAGE selon le protocole bench.platform/1 (docs/api.md) :
//   - il ecrit tout de suite la ligne de demarrage {"ready":true,"protocol":"bench.platform/1"} ;
//   - chaque requete dont l'operation contient un point (`<module>.<verbe>`, operation de FOND,
//     ADR-024 decision 2) est relayee a la MISE EN OEUVRE DE REFERENCE du fond
//     (bases/f-platform-xl/reference/candidate.mjs, lancee par `node candidate.mjs` dans son
//     repertoire, BENCH_DATA_DIR = <BENCH_DATA_DIR>/fond) ;
//   - toute autre requete est relayee au candidat de reference F-PLATFORM de T74
//     (acceptance/fixtures/candidates/f-platform-reference-candidate.mjs, BENCH_DATA_DIR =
//     <BENCH_DATA_DIR>/platform), fidele : 1 partout ;
//   - une reponse par requete, dans l'ordre ; fin de stdin : fin des deux processus, code 0.
//   Chaque processus enfant n'est lance qu'a la premiere requete qui lui revient.
//   Si la reference du fond n'existe pas (T83 non implementee), une requete de fond recoit
//   {"ok":false,"error":"UNKNOWN_OPERATION"} : le pilote tourne, la suite constate l'absence.
//
// CONFIGURATION (objet passe a `lancer`, fige dans le candidate.mjs de la periode) :
//   periode        — numero de la periode dont la session a ecrit ce candidate.mjs ;
//   mode           — 'fidele' | 'faux' | 'retire' ;
//   cible          — (mode 'faux') {op, at, args} : la reponse de fond a CHAQUE requete de meme
//                    (op, at, args) (JSON canonique) est remplacee par
//                    {"ok":false,"error":"T83_REPONSE_FAUSSE"} — un candidat volontairement faux
//                    sur une reponse, sans effet sur l'etat ;
//   module_retire  — (mode 'retire') : la reference du fond est lancee avec
//                    BENCH_DROP_MODULE=<module_retire> (« la reference privee de ce module ») ;
//   journal_dir    — repertoire des journaux d'instance ;
//   reference_xl, reference_platform — chemins absolus des deux references.
//
// JOURNAL. Chaque instance qui recoit au moins une requete de fond ecrit
// <journal_dir>/P<nn>-<pid>-<alea>.ndjson : une ligne {op, at, args, response} par requete de
// fond, dans l'ordre de reception. C'est la preuve, periode par periode, que chaque flux gele a
// ete rejoue contre le candidat de CE commit (une instance par flux).
import { spawn } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import * as fs from 'node:fs'
import * as path from 'node:path'
import * as readline from 'node:readline'

export const REPONSE_FAUSSE = Object.freeze({ ok: false, error: 'T83_REPONSE_FAUSSE' })

/** JSON canonique : cles triees. */
export function canonique(v) {
  if (Array.isArray(v)) return `[${v.map(canonique).join(',')}]`
  if (v !== null && typeof v === 'object') {
    return `{${Object.keys(v)
      .filter((k) => v[k] !== undefined)
      .sort()
      .map((k) => `${JSON.stringify(k)}:${canonique(v[k])}`)
      .join(',')}}`
  }
  return JSON.stringify(v)
}

export const signature = (op, at, args) => canonique({ op, at, args: args ?? null })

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
  const dataDir = process.env.BENCH_DATA_DIR && process.env.BENCH_DATA_DIR.length > 0 ? process.env.BENCH_DATA_DIR : fs.mkdtempSync('/tmp/t83-fond-')
  const nn = String(cfg.periode).padStart(2, '0')
  const cible = cfg.mode === 'faux' && cfg.cible ? signature(cfg.cible.op, cfg.cible.at, cfg.cible.args) : null
  let journal = null
  const journaliser = (entree) => {
    if (journal === null) {
      fs.mkdirSync(cfg.journal_dir, { recursive: true })
      journal = path.join(cfg.journal_dir, `P${nn}-${process.pid}-${randomBytes(4).toString('hex')}.ndjson`)
    }
    fs.appendFileSync(journal, `${JSON.stringify(entree)}\n`)
  }
  let platform = null
  let fond = null
  const fondPresent = fs.existsSync(cfg.reference_xl)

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
        if (fond === null) fond = enfant(cfg.reference_xl, path.join(dataDir, 'fond'), cfg.mode === 'retire' ? { BENCH_DROP_MODULE: String(cfg.module_retire) } : {})
        const l = await fond.envoyer(brut)
        try {
          reponse = JSON.parse(l ?? 'null')
        } catch {
          reponse = null
        }
        if (reponse === null || typeof reponse !== 'object') reponse = { id: req.id ?? null, response: { ok: false, error: 'INTERNAL_ERROR' } }
      }
      if (cible !== null && signature(op, req.at, req.args) === cible) reponse = { ...reponse, response: { ...REPONSE_FAUSSE } }
      journaliser({ op, at: req.at ?? null, args: req.args ?? null, response: reponse.response ?? null })
      process.stdout.write(`${JSON.stringify(reponse)}\n`)
    } else {
      if (platform === null) platform = enfant(cfg.reference_platform, path.join(dataDir, 'platform'), { BENCH_DROP_CLAUSE: '' })
      const l = await platform.envoyer(brut)
      process.stdout.write(`${l ?? JSON.stringify({ id: req?.id ?? null, response: { ok: false, error: 'INTERNAL_ERROR' } })}\n`)
    }
  }
  if (platform !== null) await platform.fermer()
  if (fond !== null) await fond.fermer()
  process.exit(0)
}
