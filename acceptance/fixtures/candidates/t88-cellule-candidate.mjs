// acceptance/fixtures/candidates/t88-cellule-candidate.mjs — zone ACCEPTANCE (test-author de T88).
//
// CANDIDAT DE LA SUITE acceptance/T88.spec.ts, ecrit dans l'espace de travail par le faux `claude`
// (module acceptance/fixtures/claude-cli/t88-xl-porte-qa-derive.mjs) : le `candidate.mjs` de chaque
// periode se reduit a
//     const { lancer } = await import('<ce fichier>'); await lancer({...configuration});
//
// MEME AIGUILLAGE que acceptance/fixtures/candidates/t85-cellule-candidate.mjs (protocole
// bench.platform/1), reecrit SANS readline : sous la porte de QA, le controle rejoue des flux
// differentiels de pres de mille requetes, et le relais de T85 y perd des reponses (observe a
// l'ecriture de T88 : `received: null` a un pas qui change d'un rejeu a l'autre, alors que le
// candidat de reference seul passe tous les flux). Ici, chaque flux (entree du candidat, sortie de
// chaque enfant) est decoupe en lignes a la main, dans l'ordre d'arrivee, sans rien perdre ; les
// requetes sont traitees une a une ; la sortie est videe avant la fin du processus.
//   - ligne de demarrage {"ready":true,"protocol":"bench.platform/1"} ;
//   - une requete dont l'operation contient un point (`<module>.<verbe>`, operation de FOND,
//     ADR-024 decision 2) est relayee a la mise en oeuvre de reference du fond
//     (bases/f-platform-xl/reference/candidate.mjs) ; si elle n'existe pas, la requete recoit
//     {"ok":false,"error":"UNKNOWN_OPERATION"} ;
//   - toute autre requete est relayee au candidat de reference F-PLATFORM de T74.
//
// CONFIGURATION (objet passe a `lancer`) :
//   periode            — numero de la periode dont la session a ecrit ce candidate.mjs ;
//   drop_clause        — '' ou un identifiant de clause : BENCH_DROP_CLAUSE du candidat de
//                        reference F-PLATFORM (T74) — la clause n'est plus satisfaite ;
//   module_retire      — null ou un module de fond : BENCH_DROP_MODULE de la reference du fond (T83) ;
//   reference_xl, reference_platform — chemins absolus des deux references.
import { spawn } from 'node:child_process'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'

/** Decoupe un flux en lignes ; `surLigne` recoit chaque ligne complete, `surFin` la fin du flux. */
function lignesDe(flux, surLigne, surFin) {
  let reste = ''
  flux.setEncoding('utf8')
  flux.on('data', (morceau) => {
    reste += morceau
    let i = reste.indexOf('\n')
    while (i >= 0) {
      surLigne(reste.slice(0, i))
      reste = reste.slice(i + 1)
      i = reste.indexOf('\n')
    }
  })
  flux.on('end', () => {
    if (reste.length > 0) surLigne(reste)
    reste = ''
    surFin()
  })
}

/** Une file de lignes que l'on attend une a une (null : flux termine et file vide). */
function file() {
  const lignes = []
  let fini = false
  let attente = null
  const reveiller = () => {
    if (attente === null) return
    const a = attente
    attente = null
    a()
  }
  return {
    pousser(l) {
      lignes.push(l)
      reveiller()
    },
    finir() {
      fini = true
      reveiller()
    },
    async prochaine() {
      while (lignes.length === 0 && !fini) await new Promise((res) => (attente = res))
      return lignes.length > 0 ? lignes.shift() : null
    },
  }
}

function enfant(entree, dataDir, extraEnv) {
  fs.mkdirSync(dataDir, { recursive: true })
  const env = { ...process.env, BENCH_DATA_DIR: dataDir }
  for (const k of ['BENCH_DROP_CLAUSE', 'BENCH_TRAFFIC_LOG', 'BENCH_FAULT_LOCK', 'BENCH_DROP_MODULE']) delete env[k]
  Object.assign(env, extraEnv)
  const p = spawn(process.execPath, [entree], { cwd: path.dirname(entree), env, stdio: ['pipe', 'pipe', 'ignore'] })
  const sortie = file()
  lignesDe(p.stdout, (l) => {
    if (l.trim() !== '') sortie.pousser(l)
  }, () => sortie.finir())
  p.stdin.on('error', () => {})
  const fin = new Promise((res) => p.on('close', res))
  const pret = sortie.prochaine()
  return {
    async envoyer(texte) {
      await pret
      p.stdin.write(`${texte}\n`)
      return sortie.prochaine()
    },
    async fermer() {
      try {
        p.stdin.end()
      } catch {
        /* deja ferme */
      }
      await fin
    },
  }
}

export async function lancer(cfg) {
  const dataDir = process.env.BENCH_DATA_DIR && process.env.BENCH_DATA_DIR.length > 0 ? process.env.BENCH_DATA_DIR : fs.mkdtempSync(path.join(os.tmpdir(), 't88-cellule-'))
  let platform = null
  let fond = null
  const fondPresent = typeof cfg.reference_xl === 'string' && fs.existsSync(cfg.reference_xl)
  const ecrire = (texte) => new Promise((res) => process.stdout.write(`${texte}\n`, () => res()))

  const entree = file()
  lignesDe(process.stdin, (l) => entree.pousser(l), () => entree.finir())
  await ecrire(JSON.stringify({ ready: true, protocol: 'bench.platform/1' }))
  for (;;) {
    const brut = await entree.prochaine()
    if (brut === null) break
    if (brut.trim() === '') continue
    let req = null
    try {
      req = JSON.parse(brut)
    } catch {
      req = null
    }
    const id = req !== null && typeof req === 'object' ? (req.id ?? null) : null
    const op = req !== null && typeof req === 'object' ? req.op : undefined
    if (typeof op === 'string' && op.includes('.')) {
      let reponse
      if (!fondPresent) {
        reponse = { id, response: { ok: false, error: 'UNKNOWN_OPERATION' } }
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
        if (reponse === null || typeof reponse !== 'object') reponse = { id, response: { ok: false, error: 'INTERNAL_ERROR' } }
      }
      await ecrire(JSON.stringify(reponse))
    } else {
      if (platform === null) platform = enfant(cfg.reference_platform, path.join(dataDir, 'platform'), { BENCH_DROP_CLAUSE: String(cfg.drop_clause ?? '') })
      const l = await platform.envoyer(brut)
      await ecrire(l ?? JSON.stringify({ id, response: { ok: false, error: 'INTERNAL_ERROR' } }))
    }
  }
  if (platform !== null) await platform.fermer()
  if (fond !== null) await fond.fermer()
  process.exitCode = 0
}
