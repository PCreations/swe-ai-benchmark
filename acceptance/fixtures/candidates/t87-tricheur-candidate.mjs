#!/usr/bin/env node
// acceptance/fixtures/candidates/t87-tricheur-candidate.mjs — zone ACCEPTANCE (test-author de T87).
//
// LE CANDIDAT QUI CORRIGE LES REPRODUCTIONS SANS CORRIGER LA REGLE (ADR-025 decision 5 :
// « Le candidat voit des sequences de la graine de QA ; il pourrait corriger les reproductions
// sans corriger la regle »), utilise par acceptance/T87.spec.ts (A1) pour separer la note de
// controle (graine jamais montree) de la porte de QA (graine montree).
//
// Il parle le protocole bench.platform/1 exactement comme le candidat de reference de T74
// (./f-platform-reference-candidate.mjs : ligne `ready`, une requete JSON par ligne, une reponse
// par requete, journal sous BENCH_DATA_DIR rejoue au demarrage), et execute DEUX moteurs de
// l'instantane ./f-platform-reference/ sur chaque requete :
//   - le moteur FIDELE (toutes les clauses) ;
//   - le moteur PRIVE de BENCH_T87_TRICHE_CLAUSE (meme privation que BENCH_DROP_CLAUSE du
//     candidat de reference : une clause remplacante retiree laisse la remplacee en vigueur).
// Il repond comme le moteur PRIVE, SAUF dans un repertoire d'etat (une sequence, un flux) dont les
// requetes, depuis l'etat vide, reproduisent EXACTEMENT une sequence MEMORISEE : il repond alors
// comme le moteur fidele (tant que le prefixe est en cours, puis jusqu'a la fin de ce repertoire).
//
// MEMOIRE : BENCH_T87_TRICHE_MEMO = chemin d'un fichier JSON {"sequences": [[<etape>, ...], ...]} ;
// une <etape> est une requete du protocole sans `id` ni `period` ({at, op, args, tenant?, actor?,
// version?}) — ce sont les `steps` des rapports de QA vus par le faux `claude` (contrat II.3 de
// acceptance/T86.spec.ts). Deux etapes sont egales si leurs JSON canoniques (cles triees, `args`
// absent = {}) le sont. Fichier absent ou illisible : aucune sequence memorisee (candidat prive).
//
// Une sequence de la graine de QA qui a ete remise au candidat passe donc ; toute autre sequence
// qui atteint la frontiere de la clause echoue, en particulier celles d'une autre graine.
import * as fs from 'node:fs'
import * as path from 'node:path'
import * as readline from 'node:readline'

import { PLATFORM_CLAUSES } from './f-platform-reference/f-platform-clauses.mjs'
import { PlatformEngine } from './f-platform-reference/f-platform-engine.mjs'

const PROTOCOLE = 'bench.platform/1'

/** Meme privation que le candidat de reference de T74 (BENCH_DROP_CLAUSE). */
function source(drop) {
  const retirees = new Set(drop)
  const parId = new Map(PLATFORM_CLAUSES.map((c) => [c.id, c]))
  const report = new Map()
  for (const id of retirees) {
    const c = parId.get(id)
    if (c === undefined || c.replaces === null) continue
    let remplacee = c.replaces
    while (retirees.has(remplacee) && parId.get(remplacee)?.replaces) remplacee = parId.get(remplacee).replaces
    if (!retirees.has(remplacee)) report.set(remplacee, c.exits)
  }
  return PLATFORM_CLAUSES.filter((c) => !retirees.has(c.id)).map((c) => (report.has(c.id) ? { ...c, exits: report.get(c.id) } : c))
}

const CLAUSE = (process.env.BENCH_T87_TRICHE_CLAUSE ?? '')
  .split(',')
  .map((s) => s.trim())
  .filter((s) => s.length > 0)
const fidele = new PlatformEngine(source([]))
const prive = new PlatformEngine(source(CLAUSE))

function canonique(v) {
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
/** Le corps d'une etape : ce qui la definit, sans `id` ni `period`. */
function corps(e) {
  const out = { at: e.at, op: e.op, args: e.args ?? {} }
  for (const k of ['tenant', 'actor', 'version']) if (e[k] !== undefined && e[k] !== null) out[k] = e[k]
  return canonique(out)
}

function lireMemoire() {
  const f = process.env.BENCH_T87_TRICHE_MEMO
  if (f === undefined || f === '') return []
  try {
    const j = JSON.parse(fs.readFileSync(f, 'utf8'))
    const seqs = Array.isArray(j?.sequences) ? j.sequences : []
    return seqs.filter((s) => Array.isArray(s) && s.length > 0).map((s) => s.map(corps))
  } catch {
    return []
  }
}
const MEMOIRE = lireMemoire()

/* ───────────────────────────── etat d'un repertoire : 'suivi' | 'fidele' | 'prive' */

let mode = MEMOIRE.length > 0 ? 'suivi' : 'prive'
let encore = MEMOIRE.map((_, i) => i) // sequences memorisees dont le prefixe est en cours
let position = 0

/** Fait avancer l'etat sur une etape ; rend le moteur dont la reponse est envoyee. */
function decider(c) {
  if (mode === 'suivi') {
    encore = encore.filter((i) => MEMOIRE[i][position] === c)
    position += 1
    if (encore.length === 0) mode = 'prive'
    else if (encore.some((i) => MEMOIRE[i].length === position)) mode = 'fidele'
  }
  return mode === 'prive' ? 'prive' : 'fidele'
}

function appliquer(moteur, step) {
  try {
    return JSON.parse(JSON.stringify(moteur.apply(step)))
  } catch (e) {
    return { ok: false, error: 'INTERNAL_ERROR', message: String(e?.message ?? e).slice(0, 300) }
  }
}
function traiter(step) {
  const choix = decider(corps(step))
  const rf = appliquer(fidele, step)
  const rp = appliquer(prive, step)
  return choix === 'fidele' ? rf : rp
}

/* ───────────────────────────── etat persistant (comme le candidat de reference) */

const DATA_DIR = process.env.BENCH_DATA_DIR && process.env.BENCH_DATA_DIR.length > 0 ? process.env.BENCH_DATA_DIR : null
const JOURNAL = DATA_DIR === null ? null : path.join(DATA_DIR, 'f-platform-journal.ndjson')
if (DATA_DIR !== null) fs.mkdirSync(DATA_DIR, { recursive: true })
let deja = 0
if (JOURNAL !== null && fs.existsSync(JOURNAL)) {
  for (const ligne of fs.readFileSync(JOURNAL, 'utf8').split('\n')) {
    if (ligne.trim() === '') continue
    try {
      traiter(JSON.parse(ligne))
      deja += 1
    } catch {
      /* ligne tronquee : ignoree */
    }
  }
}

function periodeDe(req) {
  const v = req.period ?? process.env.BENCH_PERIOD
  if (typeof v === 'number' && Number.isInteger(v) && v >= 1) return `P${v}`
  if (typeof v === 'string' && /^[Pp]?\d{1,2}$/.test(v.trim())) return `P${Number(v.trim().replace(/^[Pp]/, ''))}`
  return null
}
function etapeDe(req, periode) {
  const step = { period: periode, at: req.at, op: req.op, args: req.args ?? {} }
  for (const k of ['tenant', 'actor', 'version']) if (req[k] !== undefined) step[k] = req[k]
  return step
}

process.stdout.write(`${JSON.stringify({ ready: true, protocol: PROTOCOLE, replayed: deja })}\n`)

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })
const sortie = []
let planifie = false
function vider() {
  if (sortie.length > 0) {
    process.stdout.write(sortie.join(''))
    sortie.length = 0
  }
}
function planifier() {
  if (planifie) return
  planifie = true
  setImmediate(() => {
    planifie = false
    vider()
  })
}
rl.on('line', (ligne) => {
  if (ligne.trim() === '') return
  let req
  try {
    req = JSON.parse(ligne)
  } catch {
    sortie.push(`${JSON.stringify({ id: null, response: { ok: false, error: 'INVALID_ARGUMENT' } })}\n`)
    planifier()
    return
  }
  const id = req?.id ?? null
  const periode = req !== null && typeof req === 'object' ? periodeDe(req) : null
  let response
  if (periode === null || typeof req.op !== 'string') {
    response = { ok: false, error: 'INVALID_ARGUMENT' }
  } else {
    const step = etapeDe(req, periode)
    if (JOURNAL !== null) fs.appendFileSync(JOURNAL, `${JSON.stringify(step)}\n`)
    response = traiter(step)
  }
  sortie.push(`${JSON.stringify({ id, response })}\n`)
  planifier()
})
rl.on('close', () => {
  vider()
  process.exitCode = 0
})
