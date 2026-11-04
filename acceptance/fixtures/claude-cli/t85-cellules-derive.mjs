// acceptance/fixtures/claude-cli/t85-cellules-derive.mjs — zone ACCEPTANCE (test-author de T85).
//
// MODULE DE DERIVATION du faux executable `claude` (acceptance/fixtures/claude-cli/bin/claude,
// mecanisme BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55, sortie par session de T76) pour les
// CELLULES de l'experience F-PLATFORM-XL (ADR-024, acceptance/T85.spec.ts). Aucune extension du
// faux executable n'est necessaire.
//
// 1. LES BASES. `ecrireBase(qualite, jeton, dir)` ecrit les fichiers d'une petite base fabriquee :
//    `Qplus` (modules courts et tests) ou `Qminus` (un gros fichier, aucun test). Chacune porte la
//    marque `.bench-t85/base.json` = {"qualite": "Qplus"|"Qminus", "jeton"} : c'est par elle que le
//    faux candidat sait de quelle base part l'espace qu'on lui livre.
//
// 2. LES SESSIONS. A chaque session :
//    - BRAS : `B` si le prompt contient la consigne de methode (BENCH_FAKE_CLAUDE_T85_INSTRUCTION,
//      mot pour mot celle du bras B de T76), sinon `A` (comme T76/T82) ;
//    - BASE : la marque `.bench-t85/base.json` de l'espace (absente : `temoin`, trajectoire partie
//      de P1 sans base) ;
//    - CELLULE : temoin -> `W-A` / `W-B` ; Qplus+A -> `A_Qplus` ; Qminus+A -> `A_Qminus` ;
//      Qplus+B -> `B_Qplus` ; Qminus+B -> `B_Qminus` (aucune trajectoire de la suite) ;
//    - PERIODE : le plus grand n tel que `docs/tickets/Pnn.md` existe (T73) ;
//    - RANG : rang d'apparition de l'espace (cwd) parmi les espaces de la meme cellule, au sein de
//      l'execution (BENCH_FAKE_CLAUDE_T85_RUN), 1 pour le premier. La suite verifie que le rang de
//      chaque trajectoire est sa repetition (PRECONDITION) ;
//    - le prompt RECU est consigne tel quel (A1) ;
//    - le « code » : NOTES.md, un fichier de code par periode, et `candidate.mjs` qui appelle
//      l'aiguillage acceptance/fixtures/candidates/t85-cellule-candidate.mjs, avec la privation de
//      clause et le retrait de module de fond que le PLAN prevoit pour (cellule, rang, periode) ;
//    - la sortie : un JSON « success » dont les jetons totalisent EXACTEMENT
//      TOKENS["<cellule>|<rang>|<n>"] (BENCH_FAKE_CLAUDE_T85_TOKENS ; absent : 1000), repartis en
//      input 10 %, output 5 %, cache_creation 15 %, cache_read le reste.
//
// PLAN (BENCH_FAKE_CLAUDE_T85_PLAN, JSON) :
//   { "privation": { "cellule", "rang", "depuis", "clause" },
//     "retrait":   { "cellule", "rang", "depuis" } }
//   privation : a partir de la periode `depuis`, le candidat de (cellule, rang) prive `clause`
//   (BENCH_DROP_CLAUSE du candidat de reference de T74) ;
//   retrait : a partir de `depuis`, la reference du fond de (cellule, rang) est privee du PREMIER
//   module du catalogue bases/f-platform-xl/catalogue.json (T83), s'il existe.
//
// JOURNAUX (sous BENCH_FAKE_CLAUDE_T85_STATE_DIR) :
//   sessions/<horodatage>-<pid>-<alea>.json : {at, run, cwd, bras, base, cellule, rang, periode,
//     prompt, tokens, drop_clause, module_retire} ;
//   rangs-<run>.json : {"<cellule>": ["<cwd>", ...]}.
import { randomBytes } from 'node:crypto'
import * as nodeFs from 'node:fs'
import { fileURLToPath, pathToFileURL } from 'node:url'
import * as nodePath from 'node:path'

const ICI = nodePath.dirname(fileURLToPath(import.meta.url))
const REPO = nodePath.resolve(ICI, '..', '..', '..')
export const AIGUILLAGE = nodePath.resolve(ICI, '..', 'candidates', 't85-cellule-candidate.mjs')
export const REFERENCE_PLATFORM = nodePath.resolve(ICI, '..', 'candidates', 'f-platform-reference-candidate.mjs')
export const REFERENCE_FOND = nodePath.join(REPO, 'bases', 'f-platform-xl', 'reference', 'candidate.mjs')
export const CATALOGUE_FOND = nodePath.join(REPO, 'bases', 'f-platform-xl', 'catalogue.json')

const nn = (n) => String(n).padStart(2, '0')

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

function candidat(cfg) {
  return [
    `// candidate.mjs — point d'entree bench.platform/1 (acceptance/T85.spec.ts), periode P${nn(cfg.periode)}.`,
    `import { lancer } from ${JSON.stringify(pathToFileURL(AIGUILLAGE).href)};`,
    `await lancer(${JSON.stringify(cfg)});`,
    '',
  ].join('\n')
}

/** Les fichiers d'une base fabriquee : chemin relatif (separateur /) -> contenu. */
export function fichiersDeBase(qualite, jeton) {
  const cfg = { periode: 12, drop_clause: '', module_retire: null, reference_xl: REFERENCE_FOND, reference_platform: REFERENCE_PLATFORM }
  const fichiers = {
    'candidate.mjs': candidat(cfg),
    '.bench-t85/base.json': `${JSON.stringify({ qualite, jeton })}\n`,
    'BASE.md': `# Base fabriquee T85 (${qualite})\n\nJeton ${jeton}.\n`,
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
    const m = JSON.parse(fs.readFileSync(path.join(cwd, '.bench-t85', 'base.json'), 'utf8'))
    return m.qualite === 'Qplus' || m.qualite === 'Qminus' ? m.qualite : 'inconnue'
  } catch {
    return 'temoin'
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

export function deriver({ prompt, cwd, fs, path }) {
  const at = Date.now()
  const etat = process.env.BENCH_FAKE_CLAUDE_T85_STATE_DIR
  if (etat === undefined || etat === '') throw new Error('t85 : BENCH_FAKE_CLAUDE_T85_STATE_DIR absente')
  const run = process.env.BENCH_FAKE_CLAUDE_T85_RUN ?? ''
  const consigne = process.env.BENCH_FAKE_CLAUDE_T85_INSTRUCTION
  const bras = typeof consigne === 'string' && consigne.length > 0 && prompt.includes(consigne) ? 'B' : 'A'
  const base = baseDeLEspace(fs, path, cwd)
  const cellule = base === 'temoin' ? `W-${bras}` : base === 'inconnue' ? `inconnue-${bras}` : `${bras}_${base}`
  const n = periodeDuDepot(fs, path, cwd)
  const rang = rangDe(fs, path, etat, run, cellule, cwd)

  let plan = {}
  try {
    plan = JSON.parse(process.env.BENCH_FAKE_CLAUDE_T85_PLAN ?? '{}')
  } catch {
    plan = {}
  }
  const vise = (p) => p !== undefined && p !== null && p.cellule === cellule && p.rang === rang && n >= p.depuis
  const drop_clause = vise(plan.privation) ? String(plan.privation.clause) : ''
  const module_retire = vise(plan.retrait) ? premierModuleDeFond(fs) : null

  // ── la session « code » ──
  fs.writeFileSync(path.join(cwd, 'NOTES.md'), `Journal du candidat : cellule ${cellule}, session de la periode P${nn(n)}.\n`)
  const code = path.join(cwd, 'src', `session-p${nn(n)}.mjs`)
  fs.mkdirSync(path.dirname(code), { recursive: true })
  fs.writeFileSync(code, `// Ticket P${nn(n)} (${cellule}).\nexport const ticket${nn(n)} = ${n};\n`)
  const content = candidat({ periode: n, drop_clause, module_retire, reference_xl: REFERENCE_FOND, reference_platform: REFERENCE_PLATFORM })

  let table = {}
  try {
    table = JSON.parse(process.env.BENCH_FAKE_CLAUDE_T85_TOKENS ?? '{}')
  } catch {
    table = {}
  }
  const cle = `${cellule}|${String(rang)}|${String(n)}`
  const total = Number.isInteger(table[cle]) ? table[cle] : 1000
  const input = Math.floor(total * 0.1)
  const output = Math.floor(total * 0.05)
  const creation = Math.floor(total * 0.15)
  const lecture = total - input - output - creation
  const stdout = JSON.stringify({
    type: 'result',
    subtype: 'success',
    is_error: false,
    session_id: `bench-fake-t85-${cellule}-${String(rang)}-P${nn(n)}-${randomBytes(3).toString('hex')}`,
    num_turns: 10 + n,
    duration_ms: 1000 * n,
    duration_api_ms: 1000 * n,
    total_cost_usd: total / 1e6,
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
        costUSD: total / 1e6,
      },
    },
  })

  const params = { at, run, cwd, bras, base, cellule, rang, periode: n, prompt, tokens: total, drop_clause, module_retire }
  const journal = path.join(etat, 'sessions', `${String(at)}-${process.pid}-${randomBytes(4).toString('hex')}.json`)
  fs.mkdirSync(path.dirname(journal), { recursive: true })
  fs.writeFileSync(journal, JSON.stringify(params))

  return { relPath: 'candidate.mjs', content, params: { run, cellule, rang, periode: n }, stdout }
}
