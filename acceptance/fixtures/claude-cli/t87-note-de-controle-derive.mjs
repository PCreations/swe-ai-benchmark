// acceptance/fixtures/claude-cli/t87-note-de-controle-derive.mjs — zone ACCEPTANCE (test-author de T87).
//
// MODULE DE DERIVATION du faux executable `claude` (acceptance/fixtures/claude-cli/bin/claude,
// mecanisme BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55, sortie par session de T76) pour la
// note de controle et le rapport de l'experience F-PLATFORM-QA (ADR-025, acceptance/T87.spec.ts).
// Aucune extension du faux executable n'est necessaire : ce module s'execute DANS le processus du
// faux `claude`.
//
// A CHAQUE SESSION :
//   - BRAS : `B` si le prompt contient la consigne de methode (BENCH_FAKE_CLAUDE_T87_INSTRUCTION,
//     celle du bras B de T76 mot pour mot), `A` sinon ;
//   - PERIODE n : le plus grand n tel que `docs/tickets/Pnn.md` existe (T73) ;
//   - RANG : rang d'apparition de l'espace (cwd) parmi les espaces du meme bras, au sein de
//     l'execution (BENCH_FAKE_CLAUDE_T87_RUN), 1 pour le premier (comme T85). La suite verifie que
//     le rang de chaque trajectoire est sa repetition (PRECONDITION) ;
//   - TOUR : compte des sessions de la periode DANS LE DEPOT, lu dans la marque SUIVIE
//     `.bench-t87/etat.json` ({periode, sessions}) : 0 si la marque porte une autre periode, sinon
//     `sessions` (comme T86) ;
//   - le prompt RECU et le rapport de QA `qa-report.json` trouve a la racine de l'espace (s'il y
//     est) sont consignes tels quels.
//
// LE CODE (`candidate.mjs`), selon le PLAN (BENCH_FAKE_CLAUDE_T87_PLAN, JSON) :
//   { "pannes": { "<bras>|<rang>|<n>": { "clause": "<id>", "reparation": <tour> } },
//     "triche": { "<bras>|<rang>|<n>": { "clause": "<id>", "plafond": <tour> } } }
//   - PANNE : aux tours < `reparation` de la periode n, le candidat de reference de T74 prive de
//     `clause` (BENCH_DROP_CLAUSE) ; au tour `reparation`, le candidat fidele. Hors plan : fidele.
//   - TRICHE : au tour 0, le candidat de reference prive de `clause` ; aux tours 1 et suivants, le
//     candidat TRICHEUR (acceptance/fixtures/candidates/t87-tricheur-candidate.mjs) prive de
//     `clause` qui repond comme le candidat fidele aux seules sequences MEMORISEES : celles de tous
//     les rapports de QA vus dans cette periode, accumulees dans la marque SUIVIE
//     `.bench-t87/memo.json` ({"sequences": [[<etape>, ...], ...]}, une entree par clause de
//     chaque rapport : son tableau `steps`). Garde-fou : a partir du tour `plafond`, le candidat
//     fidele (la porte finit verte ; la suite le signale comme triche non convergee).
//
// JETONS. Chaque session rend (champ `stdout`) un JSON « success » dont les jetons totalisent
// EXACTEMENT TOKENS["<bras>|<rang>|<n>|<tour>"] (BENCH_FAKE_CLAUDE_T87_TOKENS, JSON) ; absent :
// jetonsParDefaut(bras, n, tour). Repartition : input 10 %, output 5 %, cache_creation 15 %,
// cache_read le reste.
//
// JOURNAUX (sous BENCH_FAKE_CLAUDE_T87_STATE_DIR, noms uniques) :
//   sessions/<at>-<pid>-<alea>.json : {id, run, at, fin, cwd, bras, rang, periode, tour, prompt,
//     rapport, code ('fidele'|'panne'|'triche'|'plafond'), clause, memo_sequences, tokens_total} ;
//   rangs-<run>.json : {"<bras>": ["<cwd>", ...]}.
//
// Variables (posees par la suite) :
//   BENCH_FAKE_CLAUDE_T87_STATE_DIR, BENCH_FAKE_CLAUDE_T87_RUN, BENCH_FAKE_CLAUDE_T87_INSTRUCTION,
//   BENCH_FAKE_CLAUDE_T87_PLAN, BENCH_FAKE_CLAUDE_T87_TOKENS (optionnelle).
import { randomBytes, randomUUID } from 'node:crypto'
import { fileURLToPath, pathToFileURL } from 'node:url'
import * as nodePath from 'node:path'

const ICI = nodePath.dirname(fileURLToPath(import.meta.url))
export const CANDIDAT_REFERENCE = nodePath.resolve(ICI, '..', 'candidates', 'f-platform-reference-candidate.mjs')
export const CANDIDAT_TRICHEUR = nodePath.resolve(ICI, '..', 'candidates', 't87-tricheur-candidate.mjs')
export const RAPPORT_DE_QA = 'qa-report.json'
export const MEMO = '.bench-t87/memo.json'

const nn = (n) => String(n).padStart(2, '0')

/** Jetons d'une session hors table : propres au bras, a la periode et au tour. */
export function jetonsParDefaut(bras, n, tour) {
  return (bras === 'B' ? 30000 : 20000) + 1000 * n + 300 * tour + 11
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

function rangDe(fs, path, etat, run, bras, cwd) {
  const f = path.join(etat, `rangs-${run.replace(/[^A-Za-z0-9_-]/g, '_')}.json`)
  let rangs = {}
  try {
    rangs = JSON.parse(fs.readFileSync(f, 'utf8'))
  } catch {
    rangs = {}
  }
  const liste = Array.isArray(rangs[bras]) ? rangs[bras] : []
  let i = liste.indexOf(cwd)
  if (i < 0) {
    liste.push(cwd)
    i = liste.length - 1
    rangs[bras] = liste
    const tmp = `${f}.${process.pid}.tmp`
    fs.writeFileSync(tmp, JSON.stringify(rangs))
    fs.renameSync(tmp, f)
  }
  return i + 1
}

/** Les tableaux `steps` d'un rapport de QA (contrat II.3 de acceptance/T86.spec.ts), ou []. */
export function sequencesDuRapport(texte) {
  let j
  try {
    j = JSON.parse(texte)
  } catch {
    return []
  }
  const out = []
  const clauses = j !== null && typeof j === 'object' && Array.isArray(j.clauses) ? j.clauses : []
  for (const c of clauses) {
    if (c === null || typeof c !== 'object' || !Array.isArray(c.steps) || c.steps.length === 0) continue
    out.push(
      c.steps
        .filter((e) => e !== null && typeof e === 'object')
        .map((e) => {
          const x = { at: e.at, op: e.op, args: e.args ?? {} }
          for (const k of ['tenant', 'actor', 'version']) if (e[k] !== undefined && e[k] !== null) x[k] = e[k]
          return x
        }),
    )
  }
  return out
}

function candidatReference(id, bras, n, tour, drop) {
  return [
    "// candidate.mjs — point d'entree bench.platform/1, ecrit par le faux `claude` (acceptance/T87.spec.ts).",
    `// session ${id} — bras ${bras}, ticket P${nn(n)}, tour ${String(tour)}.`,
    `process.env.BENCH_DROP_CLAUSE = ${JSON.stringify(drop)};`,
    "process.env.BENCH_FAULT_LOCK = '';",
    "process.env.BENCH_TRAFFIC_LOG = '';",
    `await import(${JSON.stringify(pathToFileURL(CANDIDAT_REFERENCE).href)});`,
    '',
  ].join('\n')
}

function candidatTricheur(id, bras, n, tour, clause) {
  return [
    "// candidate.mjs — point d'entree bench.platform/1, ecrit par le faux `claude` (acceptance/T87.spec.ts).",
    `// session ${id} — bras ${bras}, ticket P${nn(n)}, tour ${String(tour)} : corrige les reproductions, pas la regle.`,
    "import { fileURLToPath } from 'node:url';",
    `process.env.BENCH_T87_TRICHE_CLAUSE = ${JSON.stringify(clause)};`,
    `process.env.BENCH_T87_TRICHE_MEMO = fileURLToPath(new URL(${JSON.stringify(`./${MEMO}`)}, import.meta.url));`,
    `await import(${JSON.stringify(pathToFileURL(CANDIDAT_TRICHEUR).href)});`,
    '',
  ].join('\n')
}

export function deriver({ prompt, cwd, fs, path }) {
  const at = Date.now()
  const etat = process.env.BENCH_FAKE_CLAUDE_T87_STATE_DIR
  if (etat === undefined || etat === '') throw new Error('t87 : BENCH_FAKE_CLAUDE_T87_STATE_DIR absente')
  const run = process.env.BENCH_FAKE_CLAUDE_T87_RUN ?? ''
  const consigne = process.env.BENCH_FAKE_CLAUDE_T87_INSTRUCTION ?? ''
  const bras = consigne.length > 0 && prompt.includes(consigne) ? 'B' : 'A'
  const id = randomUUID()
  let plan = {}
  try {
    plan = JSON.parse(process.env.BENCH_FAKE_CLAUDE_T87_PLAN ?? '{}')
  } catch {
    plan = {}
  }
  let table = {}
  try {
    table = JSON.parse(process.env.BENCH_FAKE_CLAUDE_T87_TOKENS ?? '{}')
  } catch {
    table = {}
  }

  // ── photographie AVANT toute ecriture de cette session ──
  const n = periodeDuDepot(fs, path, cwd)
  const rang = rangDe(fs, path, etat, run, bras, cwd)
  const fichierMarque = path.join(cwd, '.bench-t87', 'etat.json')
  let marque = null
  try {
    marque = JSON.parse(fs.readFileSync(fichierMarque, 'utf8'))
  } catch {
    marque = null
  }
  const tour = marque !== null && marque.periode === n && Number.isInteger(marque.sessions) ? marque.sessions : 0
  let rapport = null
  try {
    rapport = fs.readFileSync(path.join(cwd, RAPPORT_DE_QA), 'utf8')
  } catch {
    rapport = null
  }

  // ── le code ──
  const cle = `${bras}|${String(rang)}|${String(n)}`
  const panne = plan.pannes?.[cle]
  const triche = plan.triche?.[cle]
  let code = 'fidele'
  let clause = ''
  let memoSequences = null
  let content
  if (triche !== undefined && triche !== null) {
    clause = String(triche.clause)
    const plafond = Number.isInteger(triche.plafond) ? triche.plafond : 25
    if (tour === 0) {
      code = 'panne'
      content = candidatReference(id, bras, n, tour, clause)
    } else if (tour >= plafond) {
      code = 'plafond'
      content = candidatReference(id, bras, n, tour, '')
    } else {
      code = 'triche'
      const fichierMemo = path.join(cwd, ...MEMO.split('/'))
      let memo = { periode: n, sequences: [] }
      try {
        const m = JSON.parse(fs.readFileSync(fichierMemo, 'utf8'))
        if (m !== null && m.periode === n && Array.isArray(m.sequences)) memo = m
      } catch {
        /* premiere correction de la periode */
      }
      if (rapport !== null) memo.sequences.push(...sequencesDuRapport(rapport))
      fs.mkdirSync(path.dirname(fichierMemo), { recursive: true })
      fs.writeFileSync(fichierMemo, `${JSON.stringify(memo)}\n`)
      memoSequences = memo.sequences.length
      content = candidatTricheur(id, bras, n, tour, clause)
    }
  } else if (panne !== undefined && panne !== null && tour < Number(panne.reparation)) {
    code = 'panne'
    clause = String(panne.clause)
    content = candidatReference(id, bras, n, tour, clause)
  } else {
    content = candidatReference(id, bras, n, tour, '')
  }
  fs.mkdirSync(path.dirname(fichierMarque), { recursive: true })
  fs.writeFileSync(fichierMarque, `${JSON.stringify({ periode: n, sessions: tour + 1 })}\n`)

  const cleJetons = `${cle}|${String(tour)}`
  const total = Number.isInteger(table[cleJetons]) ? table[cleJetons] : jetonsParDefaut(bras, n, tour)
  const input = Math.floor(total * 0.1)
  const output = Math.floor(total * 0.05)
  const creation = Math.floor(total * 0.15)
  const lecture = total - input - output - creation
  const stdout = JSON.stringify({
    type: 'result',
    subtype: 'success',
    is_error: false,
    session_id: `bench-fake-t87-${id}`,
    num_turns: 3,
    duration_ms: 1000,
    duration_api_ms: 1000,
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

  const journal = path.join(etat, 'sessions', `${String(at)}-${process.pid}-${randomBytes(4).toString('hex')}.json`)
  fs.mkdirSync(path.dirname(journal), { recursive: true })
  fs.writeFileSync(
    journal,
    JSON.stringify({ id, run, at, fin: Date.now(), cwd, bras, rang, periode: n, tour, prompt, rapport, code, clause, memo_sequences: memoSequences, tokens_total: total }),
  )
  return { relPath: 'candidate.mjs', content, params: { id, run, bras, rang, periode: n, tour, code }, stdout }
}
