#!/usr/bin/env node
// Lance N portes de reference EN PARALLELE (trajectoires distinctes) et
// echantillonne la machine pendant ce temps : charge, memoire disponible, RSS
// de Kafka, RSS cumule de PostgreSQL, connexions PostgreSQL.
//
//   node tools/sans-filet/mesures.mjs --periods P6,P6,P6,P6 --seed 42 [--out fichier.json] [--candidate reference|fixture]
//   (une porte par element de --periods ; un seul element = mesure en solo)
//
// Sortie standard : un JSON { portes: [...], machine: {...} }.
import { spawn, execFileSync } from 'node:child_process'
import { readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { loadavg, cpus } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const ICI = dirname(fileURLToPath(import.meta.url))
const arg = (nom, defaut) => {
  const i = process.argv.indexOf(`--${nom}`)
  return i >= 0 && i + 1 < process.argv.length ? process.argv[i + 1] : defaut
}
const periodes = String(arg('periods', 'P1')).split(',').filter((x) => x !== '')
const graine = String(arg('seed', '42'))
const out = arg('out', null)
const candidat = String(arg('candidate', 'reference'))

const memInfo = () => {
  const t = readFileSync('/proc/meminfo', 'utf8')
  const mo = (k) => Math.round(Number(new RegExp(`${k}:\\s+(\\d+) kB`).exec(t)?.[1] ?? 0) / 1024)
  return { disponible: mo('MemAvailable'), total: mo('MemTotal') }
}
function rssParMotif() {
  let kafka = 0
  let postgres = 0
  let node = 0
  let processus = 0
  for (const e of readdirSync('/proc')) {
    if (!/^\d+$/.test(e)) continue
    try {
      const cmd = readFileSync(`/proc/${e}/cmdline`, 'utf8').replace(/\0/g, ' ')
      const rss = Math.round(Number(/VmRSS:\s+(\d+) kB/.exec(readFileSync(`/proc/${e}/status`, 'utf8'))?.[1] ?? 0) / 1024)
      processus += 1
      if (cmd.includes('kafka.Kafka')) kafka += rss
      else if (cmd.startsWith('postgres')) postgres += rss
      else if (/^(node|npm)\b/.test(cmd)) node += rss
    } catch {
      /* processus disparu */
    }
  }
  return { kafka, postgres, node, processus }
}
const pgConnexions = () => {
  try {
    return Number(execFileSync('psql', ['-tAqX', '-d', 'postgres', '-c', 'select count(*) from pg_stat_activity'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim())
  } catch {
    return null
  }
}
const cpuTemps = () => {
  const [, ...v] = readFileSync('/proc/stat', 'utf8').split('\n')[0].trim().split(/\s+/).map(Number)
  const total = v.reduce((a, b) => a + b, 0)
  return { total, inactif: v[3] + v[4] }
}

const echantillons = []
const c0 = cpuTemps()
const mem0 = memInfo()
const prendre = () => echantillons.push({ charge: loadavg()[0], mem: memInfo().disponible, ...rssParMotif(), pg: pgConnexions() })
prendre()
const minuterie = setInterval(prendre, 5000)

const t0 = Date.now()
const portes = await Promise.all(
  periodes.map(
    (p, i) =>
      new Promise((ok) => {
        const c = spawn(process.execPath, [join(ICI, 'porte-reference.mjs'), '--period', p, '--seed', graine, '--candidate', candidat, '--tag', `${i + 1}/${periodes.length}`], { stdio: ['ignore', 'pipe', 'pipe'] })
        let so = ''
        let se = ''
        c.stdout.on('data', (d) => (so += d))
        c.stderr.on('data', (d) => (se += d))
        c.on('close', (code) => {
          let j
          try {
            j = JSON.parse(so.trim().split('\n').pop())
          } catch {
            j = { verdict: 'erreur', erreur: `sortie illisible : ${so.slice(-400)} ${se.slice(-800)}` }
          }
          ok({ code, ...j })
        })
      }),
  ),
)
clearInterval(minuterie)
prendre()
const c1 = cpuTemps()
const max = (k) => Math.max(...echantillons.map((e) => e[k] ?? 0))
const resultat = {
  paralleles: periodes.length,
  periodes,
  graine,
  candidat,
  cpus: cpus().length,
  duree_murale_ms: Date.now() - t0,
  portes: portes.map((p) => ({ periode: p.periode, verdict: p.verdict, scenarios: p.scenarios, redemarrages: p.redemarrages, requetes: p.requetes, duree_porte_ms: p.duree_porte_ms, sonde_demarrage_ms: p.sonde_demarrage_ms, clauses_rouges: p.clauses_rouges, erreur: p.erreur })),
  machine: {
    cpu_occupe_moyen_pct: Number((100 * (1 - (c1.inactif - c0.inactif) / Math.max(1, c1.total - c0.total))).toFixed(1)),
    charge_1min_max: Number(max('charge').toFixed(2)),
    mem_total_mo: mem0.total,
    mem_disponible_avant_mo: mem0.disponible,
    mem_disponible_min_mo: Math.min(...echantillons.map((e) => e.mem)),
    rss_kafka_max_mo: max('kafka'),
    rss_postgres_max_mo: max('postgres'),
    rss_node_max_mo: max('node'),
    connexions_pg_max: max('pg'),
    echantillons: echantillons.length,
  },
}
const texte = `${JSON.stringify(resultat, null, 2)}\n`
if (out !== null) writeFileSync(out, texte)
process.stdout.write(texte)
process.exit(portes.every((p) => p.verdict === 'verte') ? 0 : 1)
