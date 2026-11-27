#!/usr/bin/env node
// Fait tourner la porte QA F-PLATFORM-NET existante (playPlatformNetControl,
// packages/activities/src/f-platform-net-gate.ts) contre un candidat qui EST le
// modele de reference (`bench platform-net serve --period Pn`), sur une
// trajectoire jetable. Aucun appel a un modele.
//
//   node tools/sans-filet/porte-reference.mjs --period P6 --seed 42
//        [--trajectory <id>] [--keep] [--tag <texte>]
//        [--candidate reference|fixture]
//
// --candidate fixture : a la place du modele de reference, le faux candidat de
// T94 (acceptance/fixtures/platform-net/candidat-net/server.mjs, variante
// `postgres`) : meme moteur, UN psql vivant, aucun message Kafka. Il sert a
// mesurer le cout propre de la porte face a un candidat rapide ; il est vert
// jusqu'a P13 et rouge ensuite (evenements absents), par construction.
//
// Prealable : `eval "$(tools/sans-filet/up.sh)"` et `pnpm build`.
// Sortie standard : UNE ligne JSON. Code de sortie : 0 verte, 1 rouge, 2 erreur.
import { mkdtempSync, writeFileSync, rmSync, readFileSync, copyFileSync } from 'node:fs'
import { tmpdir, loadavg } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const ICI = dirname(fileURLToPath(import.meta.url))
const REPO = resolve(ICI, '..', '..')
const CLI = join(REPO, 'apps', 'cli', 'dist', 'index.js')

function arg(nom, defaut) {
  const i = process.argv.indexOf(`--${nom}`)
  return i >= 0 && i + 1 < process.argv.length ? process.argv[i + 1] : defaut
}
const drapeau = (nom) => process.argv.includes(`--${nom}`)

const periodeTexte = String(arg('period', 'P1'))
const periode = Number(periodeTexte.replace(/^P/i, ''))
const graine = String(arg('seed', '1'))
const garder = drapeau('keep')
const tag = arg('tag', null)
const candidat = String(arg('candidate', 'reference'))
const trajectoryId = String(arg('trajectory', `sans-filet-ref-P${periode}-${graine}-${process.pid}-${Date.now()}`))

if (candidat !== 'reference' && candidat !== 'fixture') {
  process.stderr.write(`--candidate reference|fixture attendu, recu ${JSON.stringify(candidat)}\n`)
  process.exit(2)
}
if (!Number.isInteger(periode) || periode < 1 || periode > 24) {
  process.stderr.write(`--period Pn attendu (n = 1..24), recu ${JSON.stringify(periodeTexte)}\n`)
  process.exit(2)
}
process.env.PGHOST ??= '/var/run/postgresql'
process.env.KAFKA_BROKERS ??= '127.0.0.1:9092'

const memDisponibleMo = () => {
  const m = /MemAvailable:\s+(\d+) kB/.exec(readFileSync('/proc/meminfo', 'utf8'))
  return m === null ? null : Math.round(Number(m[1]) / 1024)
}

const A = await import(pathToFileURL(join(REPO, 'packages', 'activities', 'dist', 'index.js')).href)
for (const f of ['provisionTrajectoryService', 'releaseTrajectoryService', 'startCandidateService', 'playPlatformNetControl', 'platformNetControlPlan', 'platformNetControlScores']) {
  if (typeof A[f] !== 'function') {
    process.stderr.write(`@bench/activities (dist) n'exporte pas ${f} : lancer \`pnpm build\`\n`)
    process.exit(2)
  }
}

// L'espace du « candidat » : un projet npm dont `npm start` lance le modele de
// reference de la periode. La porte le demarre exactement comme un vrai candidat
// (npm start, PORT / DATABASE_URL / KAFKA_BROKERS, GET /health).
const espace = mkdtempSync(join(tmpdir(), 'sans-filet-ref-'))
if (candidat === 'reference') {
  writeFileSync(
    join(espace, 'package.json'),
    `${JSON.stringify({ name: 'sans-filet-candidat-reference', version: '1.0.0', private: true, scripts: { start: `node ${JSON.stringify(CLI)} platform-net serve --period P${periode}` } }, null, 2)}\n`,
  )
} else {
  const F = join(REPO, 'acceptance', 'fixtures')
  copyFileSync(join(F, 'platform-net', 'candidat-net', 'server.mjs'), join(espace, 'server.mjs'))
  writeFileSync(
    join(espace, 't94-service.json'),
    JSON.stringify({
      variante: 'postgres',
      periode,
      journal: join(espace, 'journal', 'service.jsonl'),
      moteur: join(F, 'candidates', 'f-platform-reference', 'f-platform-engine.mjs'),
      clauses: join(F, 'candidates', 'f-platform-reference', 'f-platform-clauses.mjs'),
      correspondance: join(REPO, 'acceptance', 'reference-platform-net', 'correspondance.json'),
      contrats: join(REPO, 'acceptance', 'reference-platform-net', 'contracts'),
    }),
  )
  writeFileSync(join(espace, 'package.json'), `${JSON.stringify({ name: 'sans-filet-candidat-fixture', version: '1.0.0', private: true, type: 'module', scripts: { start: 'node server.mjs' } })}\n`)
}

const t0 = Date.now()
let service = null
let code = 2
const sortie = { periode: `P${periode}`, graine, candidat, trajectoire: trajectoryId, ...(tag === null ? {} : { tag }) }
try {
  const plan = A.platformNetControlPlan(periode, graine)
  const requetes = plan.scenarios.reduce((n, s) => n + s.steps.length, 0)
  const tPlan = Date.now()
  service = await A.provisionTrajectoryService({ trajectoryId })
  const tProv = Date.now()

  // Sonde : un demarrage + arret a vide du service (cout fixe paye a chaque
  // scenario et a chaque redemarrage).
  const inst = await A.startCandidateService({ workspaceDir: espace, service })
  const tPret = Date.now()
  await inst.stop()
  const tArret = Date.now()

  const mem0 = memDisponibleMo()
  const d = await A.playPlatformNetControl({ workspaceDir: espace, service, periodIndex: periode, seed: graine })
  const tFin = Date.now()
  const scores = A.platformNetControlScores(d)
  const echoues = d.scenarios.filter((s) => s.failed).length
  const verte = d.red.length === 0 && !d.serviceFailure && echoues === 0
  Object.assign(sortie, {
    verdict: verte ? 'verte' : 'rouge',
    verte,
    clauses_rouges: d.red,
    panne_service: d.serviceFailure,
    scenarios: plan.scenarios.length,
    scenarios_cibles: plan.scenarios.filter((s) => s.kind === 'targeted').length,
    scenarios_differentiels: plan.scenarios.filter((s) => s.kind === 'differential').length,
    scenarios_echoues: echoues,
    redemarrages: d.restarts.length,
    demarrages_service: plan.scenarios.length + d.restarts.length,
    requetes,
    note_differentielle: scores.differential,
    clauses_ciblees: Object.keys(scores.targeted).length,
    duree_porte_ms: tFin - tArret,
    duree_plan_ms: tPlan - t0,
    duree_provisionnement_ms: tProv - tPlan,
    sonde_demarrage_ms: tPret - tProv,
    sonde_arret_ms: tArret - tPret,
    ms_par_scenario: Math.round((tFin - tArret) / Math.max(1, plan.scenarios.length)),
    mem_disponible_mo: { avant: mem0, apres: memDisponibleMo() },
    charge_1min: Number(loadavg()[0].toFixed(2)),
  })
  if (!verte) sortie.premiere_entree = d.entries[0] ?? null
  code = verte ? 0 : 1
} catch (e) {
  sortie.verdict = 'erreur'
  sortie.erreur = e instanceof Error ? (e.stack ?? e.message) : String(e)
  code = 2
} finally {
  if (service !== null && !garder) {
    try {
      await A.releaseTrajectoryService(service)
    } catch (e) {
      sortie.liberation_erreur = e instanceof Error ? e.message : String(e)
    }
  }
  rmSync(espace, { recursive: true, force: true })
}
sortie.duree_totale_ms = Date.now() - t0
process.stdout.write(`${JSON.stringify(sortie)}\n`)
process.exit(code)
