// acceptance/fixtures/claude-cli/t88-xl-porte-qa-derive.mjs — zone ACCEPTANCE (test-author de T88).
//
// MODULE DE DERIVATION du faux executable `claude` (acceptance/fixtures/claude-cli/bin/claude,
// mecanisme BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55, sortie par session de T76) pour
// l'experience F-PLATFORM-XL sous porte de QA (ADR-026, acceptance/T88.spec.ts). Il reunit, sans
// les changer, les mecanismes de t85-cellules-derive.mjs (cellules reconnues par la base, rang),
// de t86-porte-qa-derive.mjs (tour compte par une marque SUIVIE, photographie avant ecriture,
// journal des demarrages du code) et de t87-note-de-controle-derive.mjs (jetons dictes par une
// table, pannes reparees au tour prevu). Aucune extension du faux executable n'est necessaire.
//
// 1. LES BASES. `ecrireBase(qualite, jeton, dir)` ecrit les fichiers d'une PETITE base fabriquee
//    (pas les bases de T84) : `Qplus` (modules courts et tests) ou `Qminus` (un gros fichier, aucun
//    test). Chacune porte la marque `.bench-t88/base.json` = {"qualite", "jeton"} et un
//    `candidate.mjs` fidele (aiguillage t88-cellule-candidate.mjs, celui de T85 sans readline : reference F-PLATFORM de T74 et reference du fond
//    de T83). C'est par la marque que le faux candidat sait de quelle base part l'espace.
//
// 2. A CHAQUE SESSION :
//    - BRAS : `B` si le prompt contient la consigne (BENCH_FAKE_CLAUDE_T88_INSTRUCTION), `A` sinon ;
//    - BASE : la marque `.bench-t88/base.json` de l'espace (absente : `vide`) ;
//    - CELLULE : Qplus+A -> `A_Qplus` ; Qminus+A -> `A_Qminus` ; Qplus+B -> `B_Qplus` ;
//      sinon `<bras>_<base>` (aucune trajectoire de la suite) ;
//    - PERIODE n : le plus grand n tel que `docs/tickets/Pnn.md` existe (T73) ;
//    - RANG : rang d'apparition de l'espace (cwd) parmi les espaces de la meme cellule, au sein
//      de l'execution (BENCH_FAKE_CLAUDE_T88_RUN), 1 pour le premier (comme T85) ;
//    - TOUR : la marque SUIVIE `.bench-t88/etat.json` ({periode, sessions}) : 0 si elle porte une
//      autre periode, sinon `sessions` (comme T86/T87).
//
// 3. PHOTOGRAPHIE, AVANT TOUTE ECRITURE : HEAD, les fichiers SUIVIS avec leur blob
//    (`git ls-files -s`), les fichiers non suivis non ignores, le contenu de `qa-report.json` s'il
//    est a la racine de l'espace.
//
// 4. LE CODE (`candidate.mjs`) consigne chacun de ses demarrages (`lancements/<id>.log`, une
//    ligne `<Date.now()> <pid>`) puis lance l'aiguillage t88-cellule-candidate.mjs avec la configuration de la
//    periode. Selon le PLAN (BENCH_FAKE_CLAUDE_T88_PLAN, JSON) :
//      { "pannes": { "<cellule>|<rang>|<n>": { "clause": "<id>" | null, "module": true | false,
//                                              "reparation": <tour> } } }
//    aux tours < `reparation` de la periode n, la clause est privee (BENCH_DROP_CLAUSE du candidat
//    de reference de T74) et, si `module`, la reference du fond est privee du PREMIER module du
//    catalogue bases/f-platform-xl/catalogue.json (BENCH_DROP_MODULE, T83) ; au tour
//    `reparation`, et hors plan, le candidat est fidele.
//
// 5. JETONS ET DOLLARS. Chaque session rend (champ `stdout`) un JSON « success » dont les jetons
//    totalisent EXACTEMENT TOKENS["<cellule>|<rang>|<n>|<tour>"] (BENCH_FAKE_CLAUDE_T88_TOKENS ;
//    absent : jetonsParDefaut) et dont `total_cost_usd` vaut EXACTEMENT
//    COSTS["<cellule>|<rang>|<n>|<tour>"] (BENCH_FAKE_CLAUDE_T88_COSTS ; absent : total / 1e6).
//    Repartition des jetons : input 10 %, output 5 %, cache_creation 15 %, cache_read le reste.
//
// JOURNAUX (sous BENCH_FAKE_CLAUDE_T88_STATE_DIR, noms uniques, jamais de compteur partage) :
//   sessions/<at>-<pid>-<alea>.json : {id, run, at, fin, cwd, bras, base, cellule, rang, periode,
//     tour, prompt, head, suivis: [{path, blob}], non_suivis: [path], rapport, drop_clause,
//     module_retire, tokens_total, cost_usd} ;
//   lancements/<id>.log ; rangs-<run>.json : {"<cellule>": ["<cwd>", ...]}.
import { randomBytes, randomUUID } from 'node:crypto'
import { execFileSync } from 'node:child_process'
import * as nodeFs from 'node:fs'
import { fileURLToPath, pathToFileURL } from 'node:url'
import * as nodePath from 'node:path'

const ICI = nodePath.dirname(fileURLToPath(import.meta.url))
const REPO = nodePath.resolve(ICI, '..', '..', '..')
export const AIGUILLAGE = nodePath.resolve(ICI, '..', 'candidates', 't88-cellule-candidate.mjs')
export const REFERENCE_PLATFORM = nodePath.resolve(ICI, '..', 'candidates', 'f-platform-reference-candidate.mjs')
export const REFERENCE_FOND = nodePath.join(REPO, 'bases', 'f-platform-xl', 'reference', 'candidate.mjs')
export const CATALOGUE_FOND = nodePath.join(REPO, 'bases', 'f-platform-xl', 'catalogue.json')
export const RAPPORT_DE_QA = 'qa-report.json'
export const MARQUE_DE_BASE = '.bench-t88/base.json'

const nn = (n) => String(n).padStart(2, '0')
const INDEX_DE_CELLULE = { A_Qplus: 0, A_Qminus: 1, B_Qplus: 2 }

/** Jetons d'une session hors table : propres a la cellule, a la periode et au tour. */
export function jetonsParDefaut(cellule, n, tour) {
  return 10000 * (1 + (INDEX_DE_CELLULE[cellule] ?? 3)) + 1000 * n + 100 * tour + 7
}

/** Premier module du catalogue de fond (T83), ou null s'il n'existe pas. */
export function premierModuleDeFond(fs = nodeFs) {
  try {
    const c = JSON.parse(fs.readFileSync(CATALOGUE_FOND, 'utf8'))
    const m = Array.isArray(c.modules) ? c.modules[0] : undefined
    return m !== undefined && typeof m.id === 'string' ? m.id : null
  } catch {
    return null
  }
}

function configuration(periode, drop_clause, module_retire) {
  return { periode, drop_clause, module_retire, reference_xl: REFERENCE_FOND, reference_platform: REFERENCE_PLATFORM }
}

/** Les fichiers d'une base fabriquee : chemin relatif (separateur /) -> contenu. */
export function fichiersDeBase(qualite, jeton) {
  const fichiers = {
    'candidate.mjs': [
      `// candidate.mjs — base fabriquee T88 (${qualite}), fidele a P12 (acceptance/T88.spec.ts).`,
      `import { lancer } from ${JSON.stringify(pathToFileURL(AIGUILLAGE).href)};`,
      `await lancer(${JSON.stringify(configuration(12, '', null))});`,
      '',
    ].join('\n'),
    [MARQUE_DE_BASE]: `${JSON.stringify({ qualite, jeton })}\n`,
    'BASE.md': `# Base fabriquee T88 (${qualite})\n\nJeton ${jeton}.\n`,
  }
  if (qualite === 'Qplus') {
    for (let q = 1; q <= 12; q += 1) {
      fichiers[`src/p${nn(q)}.mjs`] = `// Ticket P${nn(q)}.\nexport const regle${nn(q)} = (x) => x + ${q};\n`
      fichiers[`tests/p${nn(q)}.test.mjs`] = [
        "import { test } from 'node:test';",
        "import assert from 'node:assert/strict';",
        `import { regle${nn(q)} } from '../src/p${nn(q)}.mjs';`,
        `test('P${nn(q)}', () => assert.equal(regle${nn(q)}(1), ${q + 1}));`,
        '',
      ].join('\n')
    }
  } else {
    const lignes = ['// Tout le code de la plateforme.']
    for (let q = 1; q <= 12; q += 1) lignes.push(`export const regle${nn(q)} = (x) => x + ${q};`)
    fichiers['src/app.mjs'] = `${lignes.join('\n')}\n`
  }
  return fichiers
}

/** Ecrit les fichiers d'une base dans `dir` ; rend la liste triee des chemins. */
export function ecrireBase(qualite, jeton, dir) {
  const fichiers = fichiersDeBase(qualite, jeton)
  for (const [rel, contenu] of Object.entries(fichiers)) {
    const cible = nodePath.join(dir, ...rel.split('/'))
    nodeFs.mkdirSync(nodePath.dirname(cible), { recursive: true })
    nodeFs.writeFileSync(cible, contenu)
  }
  return Object.keys(fichiers).sort()
}

function git(cwd, args) {
  const env = { ...process.env }
  for (const k of ['GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR']) delete env[k]
  try {
    return execFileSync('git', args, { cwd, env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], maxBuffer: 64 * 1024 * 1024 })
  } catch {
    return null
  }
}

function periodeDuDepot(fs, path, cwd) {
  let max = 0
  try {
    for (const f of fs.readdirSync(path.join(cwd, 'docs', 'tickets'))) {
      const m = /^P(\d{2})\.md$/.exec(f)
      if (m !== null) max = Math.max(max, Number(m[1]))
    }
  } catch {
    /* aucun ticket */
  }
  return max
}

function baseDeLEspace(fs, path, cwd) {
  try {
    const m = JSON.parse(fs.readFileSync(path.join(cwd, ...MARQUE_DE_BASE.split('/')), 'utf8'))
    return m.qualite === 'Qplus' || m.qualite === 'Qminus' ? m.qualite : 'inconnue'
  } catch {
    return 'vide'
  }
}

function rangDe(fs, path, etat, run, cellule, cwd) {
  const f = path.join(etat, `rangs-${run.replace(/[^A-Za-z0-9_-]/g, '_')}.json`)
  let rangs = {}
  try {
    rangs = JSON.parse(fs.readFileSync(f, 'utf8'))
  } catch {
    rangs = {}
  }
  const liste = Array.isArray(rangs[cellule]) ? rangs[cellule] : []
  let i = liste.indexOf(cwd)
  if (i < 0) {
    liste.push(cwd)
    i = liste.length - 1
    rangs[cellule] = liste
    const tmp = `${f}.${process.pid}.tmp`
    fs.writeFileSync(tmp, JSON.stringify(rangs))
    fs.renameSync(tmp, f)
  }
  return i + 1
}

function suivis(cwd) {
  const brut = git(cwd, ['ls-files', '-s', '-z'])
  if (brut === null) return null
  const out = []
  for (const e of brut.split('\0')) {
    const m = /^\d+ ([0-9a-f]+) \d+\t(.+)$/s.exec(e)
    if (m !== null) out.push({ path: m[2], blob: m[1] })
  }
  return out
}

function nonSuivis(cwd) {
  const brut = git(cwd, ['ls-files', '--others', '--exclude-standard', '-z'])
  return brut === null ? null : brut.split('\0').filter((p) => p.length > 0)
}

export function deriver({ prompt, cwd, fs, path }) {
  const at = Date.now()
  const etat = process.env.BENCH_FAKE_CLAUDE_T88_STATE_DIR
  if (etat === undefined || etat === '') throw new Error('t88 : BENCH_FAKE_CLAUDE_T88_STATE_DIR absente')
  const run = process.env.BENCH_FAKE_CLAUDE_T88_RUN ?? ''
  const consigne = process.env.BENCH_FAKE_CLAUDE_T88_INSTRUCTION ?? ''
  const bras = consigne.length > 0 && prompt.includes(consigne) ? 'B' : 'A'
  const id = randomUUID()
  const lireJson = (v) => {
    try {
      const j = JSON.parse(v ?? '{}')
      return j !== null && typeof j === 'object' ? j : {}
    } catch {
      return {}
    }
  }
  const plan = lireJson(process.env.BENCH_FAKE_CLAUDE_T88_PLAN)
  const jetons = lireJson(process.env.BENCH_FAKE_CLAUDE_T88_TOKENS)
  const dollars = lireJson(process.env.BENCH_FAKE_CLAUDE_T88_COSTS)

  // ── photographie AVANT toute ecriture de cette session ──
  const base = baseDeLEspace(fs, path, cwd)
  const cellule = `${bras}_${base}`
  const n = periodeDuDepot(fs, path, cwd)
  const rang = rangDe(fs, path, etat, run, cellule, cwd)
  const fichierMarque = path.join(cwd, '.bench-t88', 'etat.json')
  let marque = null
  try {
    marque = JSON.parse(fs.readFileSync(fichierMarque, 'utf8'))
  } catch {
    marque = null
  }
  const tour = marque !== null && marque.periode === n && Number.isInteger(marque.sessions) ? marque.sessions : 0
  const headBrut = git(cwd, ['rev-parse', '--verify', '--quiet', 'HEAD'])
  const head = headBrut === null ? null : headBrut.trim() || null
  let rapport = null
  try {
    rapport = fs.readFileSync(path.join(cwd, RAPPORT_DE_QA), 'utf8')
  } catch {
    rapport = null
  }
  const photo = { id, run, at, fin: null, cwd, bras, base, cellule, rang, periode: n, tour, prompt, head, suivis: suivis(cwd), non_suivis: nonSuivis(cwd), rapport }

  // ── le code ──
  const panne = plan.pannes?.[`${cellule}|${String(rang)}|${String(n)}`]
  const enPanne = panne !== undefined && panne !== null && tour < Number(panne.reparation)
  const drop_clause = enPanne && typeof panne.clause === 'string' ? panne.clause : ''
  const module_retire = enPanne && panne.module === true ? premierModuleDeFond(fs) : null
  const lancements = path.join(etat, 'lancements', `${id}.log`)
  fs.mkdirSync(path.dirname(lancements), { recursive: true })
  const content = [
    "// candidate.mjs — point d'entree bench.platform/1, ecrit par le faux `claude` (acceptance/T88.spec.ts).",
    `// session ${id} — cellule ${cellule}, rang ${String(rang)}, ticket P${nn(n)}, tour ${String(tour)}.`,
    "import { appendFileSync } from 'node:fs';",
    `appendFileSync(${JSON.stringify(lancements)}, \`\${Date.now()} \${process.pid}\\n\`);`,
    `const { lancer } = await import(${JSON.stringify(pathToFileURL(AIGUILLAGE).href)});`,
    `await lancer(${JSON.stringify(configuration(n, drop_clause, module_retire))});`,
    '',
  ].join('\n')
  fs.writeFileSync(path.join(cwd, 'candidate.mjs'), content)
  fs.writeFileSync(path.join(cwd, 'NOTES.md'), `Journal du candidat : cellule ${cellule}, periode P${nn(n)}, tour ${String(tour)}.\n`)
  fs.mkdirSync(path.dirname(fichierMarque), { recursive: true })
  fs.writeFileSync(fichierMarque, `${JSON.stringify({ periode: n, sessions: tour + 1 })}\n`)

  const cle = `${cellule}|${String(rang)}|${String(n)}|${String(tour)}`
  const total = Number.isInteger(jetons[cle]) ? jetons[cle] : jetonsParDefaut(cellule, n, tour)
  const usd = typeof dollars[cle] === 'number' ? dollars[cle] : total / 1e6
  const input = Math.floor(total * 0.1)
  const output = Math.floor(total * 0.05)
  const creation = Math.floor(total * 0.15)
  const lecture = total - input - output - creation
  const stdout = JSON.stringify({
    type: 'result',
    subtype: 'success',
    is_error: false,
    session_id: `bench-fake-t88-${id}`,
    num_turns: 3,
    duration_ms: 1000,
    duration_api_ms: 1000,
    total_cost_usd: usd,
    usage: {
      input_tokens: input,
      output_tokens: output,
      cache_creation_input_tokens: creation,
      cache_read_input_tokens: lecture,
    },
    modelUsage: {
      'bench-fake-claude-cli-model-a': {
        inputTokens: input,
        outputTokens: output,
        cacheReadInputTokens: lecture,
        cacheCreationInputTokens: creation,
        costUSD: usd,
      },
    },
  })

  const journal = path.join(etat, 'sessions', `${String(at)}-${process.pid}-${randomBytes(4).toString('hex')}.json`)
  fs.mkdirSync(path.dirname(journal), { recursive: true })
  fs.writeFileSync(journal, JSON.stringify({ ...photo, fin: Date.now(), drop_clause, module_retire, tokens_total: total, cost_usd: usd }))
  return { relPath: 'candidate.mjs', content, params: { id, run, cellule, rang, periode: n, tour }, stdout }
}
