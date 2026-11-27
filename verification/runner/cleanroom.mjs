// ─────────────────────────────────────────────────────────────────────────────
// Clean-room — AUCUNE vérification probante ne s'exécute dans l'arbre de
// travail de l'agent.
//
// POURQUOI, CONCRÈTEMENT. Dans un monorepo TypeScript, la résolution de modules
// atteint `packages/*/dist`, qui est gitignoré. Un `dist/` périmé — ou fabriqué
// — peut donc faire passer une suite qui échouerait sur un clone propre, et
// `git status --porcelain` ne le montre PAS, puisqu'il est ignoré. Une preuve
// produite dans l'arbre de travail ne prouve donc rien sur le commit.
//
// Trois règles, chacune fermant un chemin distinct vers un faux PASS :
//   1. l'exécution a lieu dans un `git worktree add --detach` neuf à HEAD ;
//   2. le résultat consommé est UNIQUEMENT celui que cette fonction vient de
//      produire, dans un répertoire nommé par nonce — jamais un fichier trouvé
//      sur le disque ;
//   3. l'état ignoré du clean-room est capturé (`--ignored=matching`) et doit
//      être vide hors liste blanche explicite.
// ─────────────────────────────────────────────────────────────────────────────
import { execFileSync, execSync } from 'node:child_process'
import { mkdirSync, rmSync, existsSync, writeFileSync, readFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { repoRoot, git, headSha } from './git.mjs'

const R = repoRoot()

/** Nonce déterministe pour ce run : pas de Math.random, mais unique par pid+HEAD. */
function nonce(tag) {
  return createHash('sha256').update(`${tag}:${process.pid}:${headSha()}`).digest('hex').slice(0, 12)
}

/**
 * Borne de la commande adjugee. C'est un garde-fou contre un processus PENDU,
 * pas un objectif de performance : elle ne change rien a ce qui est affirme.
 *
 * MESURE. Elle valait 15 min. verify:task T01 relance `pnpm verify:task` en
 * cascade, une session Jest par sonde : 760 s a c41f061, 888 s a 78a0feb
 * (12 s sous la borne), puis TUEE deux fois de suite a ac140a5 — le settle
 * d'apres RED tournait en parallele des etages de l'autre tache, sur 4 coeurs.
 * Le PASS de T01 dependait donc de la charge de la machine.
 *
 * Portee a 90 min a abc00d5 : la suite T01 seule dure 1758 s (29 min) avec
 * 67 taches au registre, et la commande adjugee l'enveloppe (verify:task,
 * empreintes). Elle doit rester au-dessus de CHAIN_TIMEOUT_MS (chains.mjs).
 * Portee a 180 min a ba276fc, avec CHAIN_TIMEOUT_MS porte a 120 min.
 * Portee a 300 min a 744856a, avec CHAIN_TIMEOUT_MS porte a 240 min (T88).
 */
export const CLEANROOM_TIMEOUT_MS = 300 * 60 * 1000

/**
 * PREPARATION FIGEE d'un checkout neuf — UNE SEULE, partagee par `bench accept`
 * et par `bench red` (T80, ADR-022 decision 3). Deux listes divergentes
 * feraient juger la porte rouge et l'attestation sur deux socles differents.
 */
export const FROZEN_PREPARE = [
  'pnpm install --frozen-lockfile --reporter=silent',
  // `--locked`, PAS `--frozen` : chez uv, `--frozen` signifie « n'examine
  // meme pas pyproject.toml », donc il rend 0 sur un manifeste desynchronise
  // du lockfile — mesure : uv 0.8.17, exit 0. `--locked` est le veritable
  // equivalent de `pnpm install --frozen-lockfile` (exit 1). Faux amis :
  // meme mot, garantie opposee, et c'est la preparation du CLEAN-ROOM.
  'uv --project analysis sync --locked',
  // BUILD DEPUIS LES SOURCES. Le plan l'exigeait — « installe
  // --frozen-lockfile, BUILD DEPUIS LES SOURCES, execute les sondes » — et
  // il manquait. Consequence mesuree sur T18 : `accept` rendait
  // reason=BLOCKED avec les sept cas non verts, alors que le tableau
  // affichait T18 READY. La sonde `fake-provider` charge
  // packages/gateway/dist/index.js ; `dist/` est gitignore, donc absent
  // d'un worktree neuf, donc la capacite manquait — dans le clean-room
  // seulement. Exactement le defaut que T14 avait deja montre : un vert (ou
  // ici un rouge) qui depend d'un artefact hors du graphe d'objets.
  //
  // Les suites Jest compilent le TS a la volee et n'avaient donc jamais
  // eu besoin de dist/ ; c'est ce qui a masque le trou jusqu'a ce qu'une
  // sonde charge un artefact construit. Cout mesure : 2,7 s.
  'pnpm build',
]

/**
 * Exécute `command` sur un checkout neuf de `rev`, et rend ce qui a été
 * réellement observé. N'interprète rien : l'adjudication appartient à l'appelant.
 */
export function runInCleanRoom({ rev = 'HEAD', command, tag = 'accept', allowIgnored = [], prepare = [], timeoutMs = CLEANROOM_TIMEOUT_MS }) {
  const id = nonce(tag)
  const dir = `${R}/.bench/scratch/${id}`
  const runDir = `${R}/.bench/run/${id}`
  rmSync(dir, { recursive: true, force: true })
  mkdirSync(runDir, { recursive: true })

  const observed = {
    nonce: id,
    rev: git(['rev-parse', rev]),
    clean_room: true,
    worktree: dir,
    run_dir: runDir,
  }

  try {
    git(['worktree', 'add', '--detach', '--quiet', dir, rev])

    // L'etat du clean-room AVANT execution : il doit etre vierge, fichiers
    // ignores compris. C'est ici qu'un dist/ parasite se verrait.
    const before = execSync('git status --porcelain --ignored=matching', {
      cwd: dir,
      encoding: 'utf8',
    }).trim()
    const strayBefore = before
      .split('\n')
      .filter(Boolean)
      .filter((l) => !allowIgnored.some((a) => l.includes(a)))
    observed.pristine = strayBefore.length === 0
    observed.stray_before = strayBefore

    if (!observed.pristine) {
      observed.verdict = 'DIRTY_CLEANROOM'
      observed.reason = `le checkout neuf n'est pas vierge : ${strayBefore.join(', ')}`
      return observed
    }

    // PREPARATION. Un checkout neuf n'a ni node_modules ni venv : la suite ne
    // peut pas tourner sans une installation FIGEE prealable. Ces commandes
    // sont enregistrees a part de la commande adjugee, pour que leur sortie ne
    // se melange jamais au rapport machine que l'appelant va lire sur stdout —
    // et pour qu'un echec d'installation soit nomme comme tel plutot que
    // maquille en suite rouge.
    observed.prepare = []
    for (const step of prepare) {
      let out = '',
        err = '',
        rc = 0
      try {
        out = execSync(step, {
          cwd: dir,
          encoding: 'utf8',
          timeout: 30 * 60 * 1000,
          maxBuffer: 64 * 1024 * 1024,
          stdio: ['ignore', 'pipe', 'pipe'],
        })
      } catch (e) {
        rc = e.status ?? 1
        out = String(e.stdout ?? '')
        err = String(e.stderr ?? '')
      }
      observed.prepare.push({ command: step, exit_code: rc, tail: (out + err).trimEnd().split('\n').slice(-20).join('\n') })
      if (rc !== 0) {
        observed.verdict = 'PREPARE_FAILED'
        observed.reason = `preparation du clean-room en echec (code ${rc}) : ${step}`
        writeFileSync(`${runDir}/observed.json`, JSON.stringify(observed, null, 2))
        return observed
      }
    }

    let stdout = '',
      stderr = '',
      code = 0
    try {
      stdout = execSync(command, {
        cwd: dir,
        encoding: 'utf8',
        timeout: timeoutMs,
        maxBuffer: 64 * 1024 * 1024,
        stdio: ['ignore', 'pipe', 'pipe'],
      })
    } catch (e) {
      code = e.status ?? 1
      stdout = String(e.stdout ?? '')
      stderr = String(e.stderr ?? '')
      // UN PROCESSUS TUE N'A PAS ECRIT UN RAPPORT ILLISIBLE : IL N'EN A ECRIT
      // AUCUN. Sans ce nom, la borne atteinte sortait en `exit 1` + stdout vide,
      // que l'appelant adjugeait NO_REPORT — et deux agents ont diagnostique
      // une fuite de JSON imbrique qui n'existait pas.
      // Mesure (node 22, execSync) : borne atteinte -> code ETIMEDOUT, status
      // null, SIGTERM ; signal exterieur (OOM, kill) -> code absent, status
      // null, signal pose. Deux causes, deux noms : on ne dit pas « trop lent »
      // d'un processus que le noyau a tue.
      if (e.code === 'ETIMEDOUT') {
        observed.verdict = 'CLEANROOM_TIMEOUT'
        observed.reason = `la commande adjugee a atteint la borne de ${Math.round(timeoutMs / 60000)} min et a ete tuee : aucun rapport n'a ete produit`
      } else if (e.status == null && e.signal) {
        observed.verdict = 'CLEANROOM_KILLED'
        observed.reason = `la commande adjugee a ete tuee par ${e.signal} avant la borne : aucun rapport n'a ete produit`
      }
    }

    observed.command = command
    observed.exit_code = code
    observed.timeout_ms = timeoutMs
    observed.stdout = stdout
    observed.stderr = stderr
    observed.stdout_sha256 = createHash('sha256').update(stdout).digest('hex')

    // Le resultat consomme est celui que NOUS venons de produire, dans un
    // repertoire nomme par nonce. Aucun fichier preexistant n'est adjuge.
    writeFileSync(`${runDir}/observed.json`, JSON.stringify(observed, null, 2))
    return observed
  } catch (e) {
    observed.verdict = 'CLEANROOM_FAILED'
    observed.reason = String(e.message).slice(0, 200)
    return observed
  } finally {
    try {
      git(['worktree', 'remove', '--force', dir])
    } catch {
      rmSync(dir, { recursive: true, force: true })
    }
    try {
      git(['worktree', 'prune'])
    } catch {}
  }
}

/**
 * Même commande dans l'arbre de travail de l'agent — UNIQUEMENT pour la
 * démonstration du contraste. Jamais pour attester quoi que ce soit.
 */
export function runInWorkingTree(command) {
  try {
    const stdout = execSync(command, { cwd: R, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] })
    return { exit_code: 0, stdout, contaminated: true }
  } catch (e) {
    return {
      exit_code: e.status ?? 1,
      stdout: String(e.stdout ?? ''),
      stderr: String(e.stderr ?? ''),
      contaminated: true,
    }
  }
}

export { repoRoot, existsSync, readFileSync }
