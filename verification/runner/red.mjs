// ─────────────────────────────────────────────────────────────────────────────
// bench red — enregistre la PORTE ROUGE sur le ledger.
//
// Sans cet enregistrement, la preuve que les cas ont été observés en échec
// AVANT toute implémentation ne vivrait que dans une conversation — précisément
// ce que §K interdit : « il n'infère pas la réussite d'une tâche d'après un
// résumé de conversation ».
//
// Ce que la porte refuse, et pourquoi :
//   • un cas VERT à ce stade est VACUOUS — un programme qui ne fait rien peut
//     satisfaire un cas mal écrit (observé pour de vrai sur T00.A4/A5) ;
//   • un rouge dont la cause est un module introuvable ou une suite qui refuse
//     de se charger n'est PAS une preuve : c'est la forme par défaut du TDD,
//     et elle ne dit rien de ce que le test vérifie ;
//   • un cas VERT n'est admis que s'il porte une CONTRE-ÉPREUVE par mutation :
//     un mutant nommé doit le tuer. Faute de quoi il est indistinguable d'un
//     cas vide.
// ─────────────────────────────────────────────────────────────────────────────
import { mkdirSync, writeFileSync, readFileSync, existsSync } from 'node:fs'
import { repoRoot, git, headSha, isClean } from './git.mjs'
import { loadRegistry } from './registry.mjs'
import { inputDigest } from './input-digest.mjs'
import { ledgerRef, appendToLedger } from './ledger.mjs'
import { runAcceptance, TEST_STATUS, caseMatcher } from './chains.mjs'
import { runInCleanRoom, FROZEN_PREPARE } from './cleanroom.mjs'

const R = repoRoot()

export const RED_REASONS = {
  VALID: ['ASSERTION_FAILED', 'STUB_NOT_IMPLEMENTED'],
  INVALID: ['MODULE_NOT_FOUND', 'TYPE_ERROR', 'SUITE_FAILED_TO_RUN'],
}

/**
 * Exécute la suite et rend l'état observé par cas — sans l'interpréter.
 *
 * La chaîne (Jest ou pytest) se déduit de `acceptance_entry`, exactement comme
 * `verify:task` (chains.mjs) : coder en dur `pnpm test` ici ferait tourner
 * Jest sur une tâche pytest, ne trouverait jamais ses cas, et transformerait
 * silencieusement « pas encore implémenté » en CASES_NOT_OBSERVED — un refus
 * qui punirait la mauvaise raison. `runAcceptance` lit en outre le rapport
 * MACHINE (JSON Jest / JUnit pytest), jamais la sortie console — la même règle
 * que chains.mjs impose à `verify:task`, que cette fonction violait jusqu'ici.
 *
 * L'identifiant d'un cas ('Txx.Ay') ne peut pas apparaître littéralement dans
 * un nom de fonction pytest : le point y est syntaxiquement interdit en Python,
 * donc un test honnête l'écrit 'Txx_Ay'. Le séparateur accepté est donc '.' OU
 * '_', jamais un troisième sens — un test Jest garde 'Txx.Ay' au mot.
 */
export function observeSuite(taskId) {
  const reg = loadRegistry()
  const task = reg.byId?.get(taskId)
  if (!task)
    return { suite_loaded: false, exit_code: 1, cases: [], raw_tail: `tache inconnue : ${taskId}` }

  const run = runAcceptance(task.acceptance_entry)
  if (!run.loaded) {
    const tail = `${run.why ?? ''}\n${(run.stderr_tail ?? '').slice(-1500)}`.trim()
    return { suite_loaded: false, exit_code: run.exit_code ?? 1, cases: [], raw_tail: tail.slice(-2000) }
  }

  const cases = []
  for (const id of task.required_cases ?? []) {
    const re = caseMatcher(id) // MEME matcheur que la verification — voir chains.mjs
    const mine = (run.tests ?? []).filter((t) => re.test(t.name))
    if (mine.length === 0) continue // jamais observe -> CASES_NOT_OBSERVED, plus bas
    const skipped = mine.some((t) => t.status === TEST_STATUS.SKIPPED)
    if (skipped) continue // §G refuse les cas sautes : ni vert, ni rouge legitime
    cases.push({ id, green: mine.every((t) => t.status === TEST_STATUS.PASS) })
  }
  return { suite_loaded: true, exit_code: run.exit_code, cases, raw_tail: (run.stderr_tail ?? '').slice(-4000) }
}

/**
 * L'ARBRE DE TRAVAIL EST-IL PROPRE ? (T80.A1, ADR-022 decision 3)
 *
 * Rend les chemins qui le salissent : modification suivie (indexee ou non,
 * suppression comprise) ou fichier NON SUIVI et NON IGNORE. Un fichier ignore
 * (node_modules/, dist/, .bench/) n'est PAS une salete : il ne peut de toute
 * facon plus atteindre la suite, qui tourne sur un checkout neuf (plus bas).
 * Le tenir pour sale rendrait la porte inutilisable sur tout arbre installe.
 *
 * `-uall` : un repertoire non suivi est detaille fichier par fichier, pour que
 * le refus NOMME les chemins au lieu d'un repertoire opaque. `-z` : aucun
 * chemin n'est cite ni echappe ; un renommage porte deux chemins, les deux
 * sont nommes.
 */
export function dirtyPaths() {
  const raw = git(['status', '--porcelain=v1', '-z', '--untracked-files=all'])
  const tokens = raw.split('\0').filter((t) => t !== '')
  const paths = []
  for (let i = 0; i < tokens.length; i += 1) {
    const t = tokens[i]
    const xy = t.slice(0, 2)
    paths.push({ status: xy, path: t.slice(3) })
    // Renommage / copie : le chemin d'origine suit, comme une entree a part.
    if (xy[0] === 'R' || xy[0] === 'C') {
      i += 1
      if (tokens[i] !== undefined) paths.push({ status: 'origine', path: tokens[i] })
    }
  }
  return paths
}

/** Prefixe de la ligne qui porte l'observation, imprimee depuis le checkout neuf. */
export const OBSERVED_MARK = 'BENCH_RED_OBSERVED '

/**
 * Observe la suite sur un CHECKOUT NEUF du commit courant (T80.A2, ADR-022
 * constat 3) — jamais dans l'arbre de travail.
 *
 * POURQUOI. Pendant T75, un `dist/` reconstruit depuis une implementation non
 * commise a fait juger VIDE DE SENS un cas qui etait rouge au commit des
 * tests. Un fichier ignore est invisible a `git status --porcelain` : le
 * controle d'arbre propre ne le voit pas. Seul un checkout neuf l'ecarte,
 * sans pour autant toucher a l'etat de l'operateur (on n'efface rien).
 *
 * Le checkout recoit EXACTEMENT la preparation figee de `bench accept`
 * (FROZEN_PREPARE) et rien d'autre : surtout pas une copie des fichiers
 * ignores de l'arbre de travail pour economiser un build — ce serait
 * reintroduire le `dist/` que l'on vient d'ecarter.
 *
 * L'observation est produite PAR LE CODE DU COMMIT (`node tools/bench
 * red:observe`, dans le checkout), puis relue ici sur une ligne marquee : le
 * resultat consomme est celui que ce run vient de produire, jamais un fichier
 * trouve sur le disque. Un clean-room en echec (preparation, borne, signal)
 * rend une suite NON CHARGEE, donc INVALID_RED — jamais un rouge.
 */
export function observeSuiteInCleanRoom(taskId) {
  const run = runInCleanRoom({
    rev: 'HEAD',
    tag: `red-${taskId}`,
    prepare: FROZEN_PREPARE,
    command: `node tools/bench red:observe ${taskId}`,
  })
  const room = { clean_room: true, nonce: run.nonce, rev: run.rev }
  const fail = (why) => ({ suite_loaded: false, exit_code: run.exit_code ?? 1, cases: [], raw_tail: why.slice(-2000), ...room })

  if (run.verdict) {
    const prep = (run.prepare ?? []).map((p) => `${p.command} -> ${p.exit_code}\n${p.tail}`).join('\n')
    return fail(`clean-room ${run.verdict} : ${run.reason ?? ''}\n${prep}`)
  }
  const line = (run.stdout ?? '')
    .split('\n')
    .reverse()
    .find((l) => l.startsWith(OBSERVED_MARK))
  if (!line)
    return fail(`le checkout neuf n'a produit aucune observation lisible (code ${run.exit_code})\n${(run.stderr ?? '').slice(-1500)}`)
  let obs
  try {
    obs = JSON.parse(line.slice(OBSERVED_MARK.length))
  } catch {
    return fail(`observation illisible depuis le checkout neuf : ${line.slice(0, 200)}`)
  }
  return { ...obs, ...room }
}

/**
 * Adjuge. Ne consomme QUE l'observation qu'on vient de produire, jamais un
 * fichier trouvé sur le disque.
 */
export function adjudicate(taskId, observed, mutationProof = {}) {
  const reg = loadRegistry()
  if (reg.problems?.length) return { verdict: 'REGISTRY_INVALID', problems: reg.problems }
  const task = reg.byId.get(taskId)
  if (!task) return { verdict: 'UNKNOWN_TASK' }

  if (!observed.suite_loaded)
    return {
      verdict: 'INVALID_RED',
      reason: 'SUITE_FAILED_TO_RUN',
      detail: "la suite ne s'est pas chargee : zero cas execute, donc aucune preuve",
    }

  const seen = new Map(observed.cases.map((c) => [c.id, c]))
  const missing = task.required_cases.filter((c) => !seen.has(c))
  if (missing.length)
    return { verdict: 'INVALID_RED', reason: 'CASES_NOT_OBSERVED', detail: missing.join(', ') }

  const rows = task.required_cases.map((id) => {
    const c = seen.get(id)
    const proof = mutationProof[id]
    if (!c.green) return { id, state: 'RED', reason: 'ASSERTION_FAILED' }
    // Un vert n'est admis qu'avec contre-epreuve par mutation.
    if (proof?.killed_by)
      return { id, state: 'GREEN_PROVEN_BY_MUTATION', killed_by: proof.killed_by, note: proof.note ?? null }
    return { id, state: 'VACUOUS', reason: 'vert sans contre-epreuve par mutation' }
  })

  const vacuous = rows.filter((r) => r.state === 'VACUOUS')
  return {
    verdict: vacuous.length ? 'INVALID_RED' : 'RED_RECORDED',
    reason: vacuous.length ? 'VACUOUS_CASES' : null,
    vacuous: vacuous.map((r) => r.id),
    rows,
  }
}

export function record(taskId, observed, adjudication, mutationProof) {
  const reg = loadRegistry()
  const task = reg.byId.get(taskId)
  const doc = {
    schema: 'bench.red/1',
    task: taskId,
    subject_commit: headSha(),
    dirty: !isClean(),
    // Lieu d'execution de la suite (T80) : un checkout neuf de subject_commit.
    clean_room: observed.clean_room ? { nonce: observed.nonce, rev: observed.rev } : false,
    input_digest: inputDigest(task, 'HEAD'),
    suite_loaded: observed.suite_loaded,
    suite_exit_code: observed.exit_code,
    verdict: adjudication.verdict,
    cases: adjudication.rows,
    mutation_proof: mutationProof,
    invalid_red_reasons: RED_REASONS.INVALID,
    note:
      'Un rouge par module introuvable ou suite non chargee n est PAS une preuve. ' +
      'Un vert a ce stade n est admis qu avec un mutant nomme qui le tue.',
  }
  // La porte rouge n'existe que si elle SURVIT a la session. Un fichier dans
  // .bench/ est gitignore et part avec le conteneur : ce serait exactement le
  // souvenir que §K interdit. L'enregistrement va donc sur la branche orpheline
  // de ledger, par la plomberie — y committer ne change jamais le tree hash des
  // sources, donc produire la preuve ne modifie pas le commit qu'elle certifie.
  const path = `red/${taskId}/${doc.subject_commit}.json`
  const content = JSON.stringify(doc, null, 2) + '\n'

  // Copie locale, pour diagnostic seulement : elle ne fait jamais foi.
  const scratch = `${R}/.bench/ledger-wt/red/${taskId}`
  mkdirSync(scratch, { recursive: true })
  writeFileSync(`${scratch}/${doc.subject_commit}.json`, content)

  const commit = appendToLedger(
    [{ path, content }],
    `red(${taskId}): porte rouge enregistree sur ${doc.subject_commit.slice(0, 8)}`
  )
  return { path, doc, ledger: commit }
}

export { existsSync, readFileSync, git, ledgerRef }
