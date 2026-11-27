// ─────────────────────────────────────────────────────────────────────────────
// Lecture du ledger — la seule source de preuve durable.
//
// Le ledger vit sur une branche ORPHELINE (`<branche>-ledger`) : y committer ne
// change jamais le tree hash des sources, ce qui satisfait littéralement
// l'anti-circularité du §G sans renoncer à la durabilité.
//
// On lit la ref, PAS un worktree : le worktree local est un artefact jetable,
// recréé depuis origin par `bench bootstrap`. Ce qui n'est pas sur la ref
// n'existe pas.
// ─────────────────────────────────────────────────────────────────────────────
import { execFileSync } from 'node:child_process'
import { rmSync } from 'node:fs'
import { git, gitOrNull, branchName, pushState, repoRoot } from './git.mjs'

export function ledgerRef() {
  return `${branchName()}-ledger`
}

/** Préfère origin/<ledger> si la ref locale est absente (cas du clone neuf). */
export function resolveLedger() {
  const ref = ledgerRef()
  if (gitOrNull(['rev-parse', '--verify', `refs/heads/${ref}`])) return { ref, scope: 'local' }
  if (gitOrNull(['rev-parse', '--verify', `refs/remotes/origin/${ref}`]))
    return { ref: `origin/${ref}`, scope: 'remote-only' }
  return { ref: null, scope: 'absent' }
}

export function ledgerState() {
  const name = ledgerRef()
  const { ref, scope } = resolveLedger()
  const push = scope === 'local' ? pushState(name) : { exists: scope !== 'absent', pushed: true, ahead: 0 }
  return { name, ref, scope, ...push, sha: ref ? gitOrNull(['rev-parse', '--short', ref]) : null }
}

/**
 * RANG D'UN FICHIER DANS L'HISTOIRE DU LEDGER — profondeur, depuis la racine,
 * du commit le plus récent qui l'a touché.
 *
 * Le piège, tombé dedans puis observé en vrai : `rev-list --count <ref> -- <f>`
 * compte les commits QUI TOUCHENT <f>, et vaut donc 1 pour tout fichier ajouté
 * une seule fois — ce qui est le cas de TOUTES les attestations. Le tri
 * devenait dégénéré, le tri stable rendait la main à l'ordre alphabétique de
 * `ls-tree`, et « l'attestation la plus récente » signifiait en fait « celle
 * dont le sha de commit se trie en dernier ». Une re-attestation pouvait donc
 * être supplantée par une ancienne : faux STALE dans un sens, faux PROVEN dans
 * l'autre, au cœur même de la dérivation de DONE.
 */
export function ledgerOrder(ref, path, opts = {}) {
  const last = gitOrNull(['rev-list', '-1', ref, '--', path], opts)
  if (!last) return 0
  return Number(gitOrNull(['rev-list', '--count', last], opts) ?? '0')
}

/** Liste les fichiers d'un répertoire du ledger. */
function lsLedger(ref, dir) {
  const out = gitOrNull(['ls-tree', '-r', '--name-only', ref, '--', dir])
  return out ? out.split('\n').filter(Boolean) : []
}

function readLedger(ref, path) {
  const raw = gitOrNull(['show', `${ref}:${path}`])
  if (raw === null) return null
  try {
    return JSON.parse(raw)
  } catch {
    return null
  }
}

/**
 * LES RANGS DE TOUS LES FICHIERS D'UN REPERTOIRE DU LEDGER, EN TROIS APPELS GIT.
 *
 * Meme valeur que `ledgerOrder(ref, f)` pour chaque fichier, mais sans deux
 * processus git par fichier : a 2 258 attestations, l'appel fichier par
 * fichier coutait plus de quatre minutes a chaque `bench resume` et a chaque
 * demarrage de Jest (jest-global-setup -> handoff.mjs), et faisait echouer
 * T42.A3 sur le plafond de 300 s de ses sous-processus.
 *
 * L'equivalence tient sur une histoire LINEAIRE (le ledger est append-only et
 * le hook pre-push refuse tout non fast-forward) : le commit le plus recent
 * qui touche f est sa premiere apparition dans `git log --name-only`, et sa
 * profondeur depuis la racine vaut N - i, ou i est son rang dans `rev-list`.
 * Si l'histoire porte un merge, on retombe sur `ledgerOrder` fichier par
 * fichier, dont la definition fait foi.
 */
export function ledgerOrders(ref, dir, files, opts = {}) {
  const out = new Map()
  const merges = gitOrNull(['rev-list', '--merges', '--count', ref], opts)
  if (merges !== '0') {
    for (const f of files) out.set(f, ledgerOrder(ref, f, opts))
    return out
  }
  const revs = (gitOrNull(['rev-list', ref], opts) ?? '').split('\n').filter(Boolean)
  const depth = new Map(revs.map((sha, i) => [sha, revs.length - i]))
  const log = gitOrNull(['log', '--format=%x00%H', '--name-only', '--no-renames', ref, '--', dir], opts) ?? ''
  const last = new Map()
  let current = null
  for (const line of log.split('\n')) {
    if (line.startsWith('\0')) current = line.slice(1)
    else if (line && current && !last.has(line)) last.set(line, current)
  }
  for (const f of files) {
    const sha = last.get(f)
    out.set(f, sha ? (depth.get(sha) ?? 0) : 0)
  }
  return out
}

/** Lit plusieurs fichiers JSON du ledger en un seul `git cat-file --batch`. */
function readLedgerBatch(ref, files) {
  const out = new Map()
  if (files.length === 0) return out
  const buf = execFileSync('git', ['cat-file', '--batch'], {
    cwd: repoRoot(),
    input: files.map((f) => `${ref}:${f}`).join('\n') + '\n',
    maxBuffer: 1024 * 1024 * 1024,
  })
  let pos = 0
  for (const f of files) {
    const nl = buf.indexOf(10, pos)
    const header = buf.subarray(pos, nl).toString('utf8')
    pos = nl + 1
    const parts = header.split(' ')
    if (parts[1] === 'missing' || parts.length < 3) continue
    const size = Number(parts[2])
    const raw = buf.subarray(pos, pos + size).toString('utf8')
    pos += size + 1
    try {
      out.set(f, JSON.parse(raw))
    } catch {
      /* illisible : ignore, comme readLedger */
    }
  }
  return out
}

/**
 * Toutes les attestations par tâche, ordonnées du plus ancien au plus récent
 * selon l'ORDRE DES COMMITS DU LEDGER — pas « une attestation qui a réussi ».
 * Deux attestations en désaccord sur le même input_digest rendent la tâche
 * CONTESTED : le cahier impose des tests de course partout (T09.A2, T12.A2,
 * T16.A2, T26.A1, T40.A4), donc accumuler des verdicts contradictoires est le
 * régime nominal, pas une curiosité.
 */
export function attestationsByTask() {
  const { ref, scope } = resolveLedger()
  const map = new Map()
  if (!ref || scope === 'absent') return map

  const files = lsLedger(ref, 'attestations').filter((f) => /^attestations\/T\d{2}\//.test(f))
  const orders = ledgerOrders(ref, 'attestations', files)
  const docs = readLedgerBatch(ref, files)
  for (const f of files) {
    const m = f.match(/^attestations\/(T\d{2})\//)
    const doc = docs.get(f)
    if (!doc) continue
    if (!map.has(m[1])) map.set(m[1], [])
    map.get(m[1]).push({ path: f, order: orders.get(f), doc })
  }
  // Départage par chemin : deux attestations écrites dans le MÊME commit de
  // ledger ont le même rang, et un ordre non déterministe ici rendrait `PROVEN`
  // dépendant de l'implémentation de `ls-tree`.
  for (const arr of map.values()) arr.sort((a, b) => a.order - b.order || a.path.localeCompare(b.path))
  return map
}

/**
 * ÉCRIT sur la branche orpheline de ledger, SANS TOUCHER À L'ARBRE DE TRAVAIL.
 *
 * C'est la contrainte qui dicte l'implémentation : `git checkout <ledger>` puis
 * commit changerait l'arbre de travail de l'agent au milieu d'une attestation,
 * et un `git worktree add` sur le ledger laisserait un répertoire de plus à
 * garder vierge. On passe donc par la plomberie, avec un INDEX DÉDIÉ
 * (`GIT_INDEX_FILE`) : l'index du dépôt n'est jamais lu ni écrit, donc rien de
 * ce qui est en cours de préparation dans l'arbre de travail ne peut se
 * retrouver dans un commit de preuve.
 *
 * APPEND-ONLY. Le nouvel arbre part TOUJOURS de l'arbre du ledger courant
 * (`read-tree`), jamais d'un index vide : une attestation n'efface jamais
 * celles qui la précèdent. Le hook `pre-push` refuse de son côté toute
 * réécriture non fast-forward de cette ref.
 */
export function appendToLedger(files, message) {
  const name = ledgerRef()
  const { ref, scope } = resolveLedger()
  if (!ref) throw new Error(`ledger absent : ni refs/heads/${name} ni origin/${name}`)

  const indexFile = `${repoRoot()}/.bench/ledger.index`
  rmSync(indexFile, { force: true })
  const env = { ...process.env, GIT_INDEX_FILE: indexFile }
  const g = (args) => git(args, { env })

  g(['read-tree', ref])
  const written = []
  for (const { path, content } of files) {
    const blob = execFileSync('git', ['hash-object', '-w', '--stdin'], {
      cwd: repoRoot(),
      input: content,
      encoding: 'utf8',
      env,
    }).trim()
    g(['update-index', '--add', '--cacheinfo', `100644,${blob},${path}`])
    written.push(path)
  }
  const tree = g(['write-tree'])
  const parent = g(['rev-parse', ref])
  const commit = execFileSync('git', ['commit-tree', tree, '-p', parent, '-m', message], {
    cwd: repoRoot(),
    encoding: 'utf8',
    env,
  }).trim()
  g(['update-ref', `refs/heads/${name}`, commit])
  rmSync(indexFile, { force: true })

  return { ref: name, commit, parent, files: written, was: scope }
}

/** Événements du ledger non encore poussés — rien n'est durable tant qu'ils restent. */
export function unpushedEvents() {
  const name = ledgerRef()
  const st = pushState(name)
  if (!st.exists) return 0
  if (st.neverPushed) return -1 // jamais poussé : inconnu mais certainement non durable
  return st.ahead ?? 0
}

export { git }
