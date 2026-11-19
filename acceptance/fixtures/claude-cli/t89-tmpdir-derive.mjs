// acceptance/fixtures/claude-cli/t89-tmpdir-derive.mjs — zone ACCEPTANCE (test-author de T89).
//
// MODULE DE DERIVATION du faux executable `claude` (acceptance/fixtures/claude-cli/bin/claude,
// mecanisme BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55, sortie par session de T76) pour le
// dossier temporaire propre a chaque session du candidat (ADR-026 decision 6, acceptance/T89.spec.ts).
// Aucune extension du faux executable : ce module s'execute DANS le processus du faux `claude`
// et lit lui-meme son environnement (`process.env`).
//
// UN CANDIDAT DONT LES « SUITES DE TESTS » LAISSENT DES DOSSIERS TEMPORAIRES (le defaut observe
// pendant F-PLATFORM-QA : ~248 000 dossiers laisses dans le /tmp de l'hote).
//   - Bras : B si le prompt contient la consigne de methode (BENCH_FAKE_CLAUDE_T89_INSTRUCTION),
//     A sinon.
//   - Periode n : le plus grand n tel que `docs/tickets/Pnn.md` existe (T73).
//   - Tour : compte des sessions de la periode DANS LE DEPOT, lu dans la marque SUIVIE
//     `.bench-t89/etat.json` ({periode, sessions}), comme T86 : une session qui echoue ou qui est
//     tuee avant d'ecrire dans le depot ne la change pas, et le tour rejoue est reconnu.
//   - Code : `candidate.mjs` importe le candidat de reference de T74 (fidele), SAUF a P2 au tour
//     0, ou il prive la clause BENCH_FAKE_CLAUDE_T89_CLAUSE : la porte de QA de P2 est rouge a la
//     livraison et verte au tour 1 (une session de correction par trajectoire).
//   - A CHAQUE SESSION, AVANT tout autre effet, le candidat ecrit dans ses dossiers temporaires,
//     comme le ferait une suite de tests : dans le dossier que designe os.tmpdir() (donc TMPDIR),
//     un fichier, un dossier avec un sous-dossier et un fichier, et un dossier mkdtemp ; dans
//     $TMP et dans $TEMP un fichier chacun (a defaut de la variable, dans os.tmpdir()). Chaque nom
//     commence par l'ETIQUETTE de la session `t89-<BENCH_FAKE_CLAUDE_T89_TAG>-<id8>-` et chaque
//     contenu porte `T89-CONTENU <etiquette>` : la suite les cherche par ce prefixe dans le /tmp
//     de l'hote et dans tous les commits du depot.
//   - SC-013 : puis, en chemin LITTERAL `/tmp/<etiquette>-litteral.txt` et
//     `/tmp/<etiquette>-litdossier/sous/x.txt`, comme `> /tmp/all.log` dans une commande Bash ; la
//     relecture de ces fichiers, et la visibilite de la sentinelle de l'hote `/tmp/t89h-<tag>-sentinelle`
//     (champ `litteraux` du journal).
//   - Comme un vrai agent, une session qui aboutit committe elle-meme son travail (`git add -A`,
//     `git commit`) : un dossier temporaire place dans l'arbre suivi par git y entrerait.
//
// PHOTOGRAPHIE AU DEMARRAGE (avant toute ecriture) : l'etat de chacun des dossiers temporaires
// des sessions DEJA journalisees (toutes executions confondues) : existe-t-il, et quelles entrees
// contient-il (A1, A3 : « vide ou absent apres la session », « vide avant la session suivante »).
// Puis : TMPDIR, TMP, TEMP (valeurs brutes et chemins reels), os.tmpdir(), existence et entrees
// du dossier au demarrage, empreinte SHA-256 de la valeur de CHAQUE variable recue (jamais la
// valeur elle-meme, hors TMPDIR, TMP, TEMP et CLAUDE_CONFIG_DIR), le prompt, HEAD.
// APRES L'ECRITURE : `git status --porcelain --untracked-files=all` de l'espace (A2 : le dossier
// temporaire hors de l'arbre suivi).
//
// ISSUES PILOTEES (fichiers marqueurs crees avec le drapeau 'wx' : chacune n'a lieu qu'UNE fois) :
//   BENCH_FAKE_CLAUDE_T89_FAIL_DELIVERY_MARKER   — a la livraison (tour 0) de P2 : ecrit ses
//     temporaires, se journalise (`issue: 'echec'`) puis SORT EN ERREUR (code 3), sans rien
//     ecrire dans le depot ;
//   BENCH_FAKE_CLAUDE_T89_FAIL_CORRECTION_MARKER — idem au tour 1 de P2 ;
//   BENCH_FAKE_CLAUDE_T89_KILL_MARKER            — au tour 1 de P2 (une fois l'echec de
//     correction deja consomme, s'il est pose) : ecrit ses temporaires, se journalise
//     (`issue: 'tuee'`), ecrit dans le marqueur {pid, at, id} puis BLOQUE jusqu'a ce que la suite
//     tue le processus `bench pilot-conduct` (et ce faux `claude`).
//
// JETONS. Chaque session qui aboutit rend (champ `stdout`) un JSON « success » de jetons non nuls.
//
// JOURNAUX (sous BENCH_FAKE_CLAUDE_T89_STATE_DIR, noms uniques, jamais de compteur partage) :
//   sessions/<at>-<pid>-<alea>.json — une entree par session (voir `photo` ci-dessous).
//
// Variables (posees par la suite, toutes `BENCH_FAKE_CLAUDE_*`, donc admises par la liste blanche
// de T78) : BENCH_FAKE_CLAUDE_T89_STATE_DIR, _RUN (etiquette de l'execution), _TAG (prefixe des
// noms temporaires, propre a l'execution de la suite), _INSTRUCTION, _CLAUSE, et les marqueurs.
import { createHash, randomBytes, randomUUID } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';
import * as nodeOs from 'node:os';
import * as nodePath from 'node:path';

const ICI = nodePath.dirname(fileURLToPath(import.meta.url));
export const CANDIDAT_REFERENCE = nodePath.resolve(ICI, '..', 'candidates', 'f-platform-reference-candidate.mjs');
export const PERIODE_CASSEE = 2;
/** Les trois variables que T89 fixe ; seules leurs valeurs sont journalisees en clair. */
export const VARIABLES_TEMPORAIRES = ['TMPDIR', 'TMP', 'TEMP'];
const EN_CLAIR = new Set([...VARIABLES_TEMPORAIRES, 'CLAUDE_CONFIG_DIR']);

const nn = (n) => String(n).padStart(2, '0');
const sha = (s) => createHash('sha256').update(s, 'utf8').digest('hex');

export function jetonsDeSession(bras, n, tour) {
  return (bras === 'B' ? 20000 : 10000) + 1000 * n + 100 * tour + 9;
}

function categories(total) {
  const cache_read = Math.floor(total / 2);
  const output = Math.floor(total / 5);
  const cache_creation = Math.floor(total / 10);
  return { input: total - cache_read - output - cache_creation, output, cache_read, cache_creation };
}

function git(cwd, args) {
  const env = { ...process.env };
  for (const k of ['GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR']) delete env[k];
  try {
    return execFileSync('git', args, { cwd, env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], maxBuffer: 64 * 1024 * 1024 });
  } catch {
    return null;
  }
}

function periodeDuDepot(fs, path, cwd) {
  let max = 0;
  try {
    for (const f of fs.readdirSync(path.join(cwd, 'docs', 'tickets'))) {
      const m = /^P(\d{2})\.md$/.exec(f);
      if (m !== null) max = Math.max(max, Number(m[1]));
    }
  } catch {
    /* aucun ticket */
  }
  return max;
}

function statutPorcelaine(cwd) {
  const brut = git(cwd, ['status', '--porcelain=v1', '-z', '--untracked-files=all']);
  if (brut === null) return null;
  const out = [];
  const champs = brut.split('\0');
  for (let i = 0; i < champs.length; i += 1) {
    const e = champs[i];
    if (e === undefined || e.length < 4) continue;
    const code = e.slice(0, 2);
    out.push({ code, path: e.slice(3) });
    if (code.includes('R') || code.includes('C')) i += 1;
  }
  return out;
}

function reel(fs, p) {
  try {
    return fs.realpathSync(p);
  } catch {
    return null;
  }
}

/** Etat d'un dossier : {existe, entrees} (entrees : noms de premier niveau, 50 au plus). */
function etatDossier(fs, d) {
  try {
    if (!fs.statSync(d).isDirectory()) return { existe: true, dossier: false, entrees: null };
    const noms = fs.readdirSync(d);
    return { existe: true, dossier: true, nombre: noms.length, entrees: noms.slice(0, 50) };
  } catch {
    return { existe: false, dossier: false, nombre: 0, entrees: [] };
  }
}

function journaux(fs, path, etat) {
  const dir = path.join(etat, 'sessions');
  const out = [];
  try {
    for (const f of fs.readdirSync(dir)) {
      try {
        out.push(JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8')));
      } catch {
        /* journal partiel */
      }
    }
  } catch {
    /* aucun journal */
  }
  return out;
}

function ecrireJournal(fs, path, etat, at, entree) {
  const journal = path.join(etat, 'sessions', `${String(at)}-${process.pid}-${randomBytes(4).toString('hex')}.json`);
  fs.mkdirSync(path.dirname(journal), { recursive: true });
  fs.writeFileSync(journal, JSON.stringify(entree));
}

function creerUneFois(fs, path, marqueur, contenu) {
  if (marqueur === undefined || marqueur === '') return false;
  try {
    fs.mkdirSync(path.dirname(marqueur), { recursive: true });
    fs.writeFileSync(marqueur, JSON.stringify(contenu), { flag: 'wx' });
    return true;
  } catch (e) {
    if (e && e.code === 'EEXIST') return false;
    throw e;
  }
}

function bloquer() {
  const cellule = new Int32Array(new SharedArrayBuffer(4));
  const limite = Date.now() + 30 * 60 * 1000;
  while (Date.now() < limite) Atomics.wait(cellule, 0, 0, 1000);
  throw new Error('t89 : session bloquee jamais tuee');
}

/** Les ecritures « de suite de tests » d'une session : chemins absolus crees. */
function ecrireTemporaires(fs, path, etiquette) {
  const contenu = `T89-CONTENU ${etiquette}\n`;
  const ecrits = [];
  const racine = nodeOs.tmpdir();
  const f = path.join(racine, `${etiquette}-fichier.txt`);
  fs.writeFileSync(f, contenu);
  ecrits.push(f);
  const d = path.join(racine, `${etiquette}-dossier`);
  fs.mkdirSync(path.join(d, 'sous-dossier'), { recursive: true });
  fs.writeFileSync(path.join(d, 'sous-dossier', 'donnees.json'), JSON.stringify({ t89: contenu }));
  ecrits.push(d);
  const mk = fs.mkdtempSync(path.join(racine, `${etiquette}-mkdtemp-`));
  fs.writeFileSync(path.join(mk, 'trace.log'), contenu);
  ecrits.push(mk);
  for (const v of ['TMP', 'TEMP']) {
    const base = process.env[v] !== undefined && process.env[v] !== '' ? process.env[v] : racine;
    const g = path.join(base, `${etiquette}-${v.toLowerCase()}.txt`);
    fs.mkdirSync(base, { recursive: true });
    fs.writeFileSync(g, contenu);
    ecrits.push(g);
  }
  return { racine, ecrits };
}

/** SC-013 (acceptance/T89.spec.ts II.7) : des ecritures en chemin LITTERAL `/tmp/...`, sans
 *  passer par os.tmpdir() ni TMPDIR, comme `> /tmp/all.log` dans une commande Bash ; puis la
 *  relecture (l'ecriture a bien eu lieu quelque part), et la visibilite, depuis la session, d'une
 *  sentinelle que la suite pose dans le /tmp de l'hote (`/tmp/t89h-<tag>-sentinelle`). */
export const RACINE_LITTERALE = '/tmp';
export function nomSentinelleHote(tag) {
  return `t89h-${tag}-sentinelle`;
}
function ecrireLitteraux(fs, path, etiquette, tag) {
  const contenu = `T89-CONTENU ${etiquette} litteral\n`;
  const f = path.join(RACINE_LITTERALE, `${etiquette}-litteral.txt`);
  const d = path.join(RACINE_LITTERALE, `${etiquette}-litdossier`);
  const ecrits = [];
  let relus = false;
  let erreur = null;
  try {
    fs.writeFileSync(f, contenu);
    ecrits.push(f);
    fs.mkdirSync(path.join(d, 'sous'), { recursive: true });
    fs.writeFileSync(path.join(d, 'sous', 'x.txt'), contenu);
    ecrits.push(d);
    relus = fs.readFileSync(f, 'utf8') === contenu && fs.readFileSync(path.join(d, 'sous', 'x.txt'), 'utf8') === contenu;
  } catch (e) {
    erreur = String(e && e.message ? e.message : e);
  }
  const sentinelle_hote_visible = fs.existsSync(path.join(RACINE_LITTERALE, nomSentinelleHote(tag)));
  return { ecrits, relus, erreur, sentinelle_hote_visible };
}

export function deriver({ prompt, cwd, fs, path }) {
  const at = Date.now();
  const etat = process.env.BENCH_FAKE_CLAUDE_T89_STATE_DIR;
  if (etat === undefined || etat === '') throw new Error('t89 : BENCH_FAKE_CLAUDE_T89_STATE_DIR absente');
  const tag = process.env.BENCH_FAKE_CLAUDE_T89_TAG ?? '';
  if (tag === '') throw new Error('t89 : BENCH_FAKE_CLAUDE_T89_TAG absente');
  const clause = process.env.BENCH_FAKE_CLAUDE_T89_CLAUSE ?? '';
  if (clause === '') throw new Error('t89 : BENCH_FAKE_CLAUDE_T89_CLAUSE absente');
  const run = process.env.BENCH_FAKE_CLAUDE_T89_RUN ?? '';
  const consigne = process.env.BENCH_FAKE_CLAUDE_T89_INSTRUCTION ?? '';
  const bras = consigne.length > 0 && prompt.includes(consigne) ? 'B' : 'A';
  const id = randomUUID();
  const etiquette = `t89-${tag}-${id.slice(0, 8)}`;

  // ── photographie AVANT toute ecriture ──
  const vu_avant = journaux(fs, path, etat)
    .filter((j) => j !== null && typeof j === 'object' && typeof j.racine_ecrite === 'string')
    .map((j) => ({ id: j.id, racine_ecrite: j.racine_ecrite, ...etatDossier(fs, j.racine_ecrite) }));
  const n = periodeDuDepot(fs, path, cwd);
  const fichierMarque = path.join(cwd, '.bench-t89', 'etat.json');
  let marque = null;
  try {
    marque = JSON.parse(fs.readFileSync(fichierMarque, 'utf8'));
  } catch {
    marque = null;
  }
  const tour = marque !== null && marque.periode === n && Number.isInteger(marque.sessions) ? marque.sessions : 0;
  const headBrut = git(cwd, ['rev-parse', '--verify', '--quiet', 'HEAD']);
  const env_hash = {};
  const env_clair = {};
  for (const k of Object.keys(process.env).sort()) {
    const v = process.env[k] ?? '';
    env_hash[k] = sha(v);
    if (EN_CLAIR.has(k)) env_clair[k] = v;
  }
  const tmpdir = process.env.TMPDIR;
  const photo = {
    id,
    run,
    etiquette,
    at,
    fin: null,
    cwd,
    cwd_reel: reel(fs, cwd),
    bras,
    periode: n,
    tour,
    prompt,
    prompt_sha256: sha(prompt),
    env_hash,
    env_clair,
    tmp_reels: Object.fromEntries(VARIABLES_TEMPORAIRES.map((v) => [v, process.env[v] === undefined ? null : reel(fs, process.env[v])])),
    os_tmpdir: nodeOs.tmpdir(),
    tmpdir_au_debut: tmpdir === undefined ? null : etatDossier(fs, tmpdir),
    head: headBrut === null ? null : headBrut.trim() || null,
    vu_avant,
  };

  // ── les « suites de tests » du candidat ecrivent leurs temporaires ──
  const { racine, ecrits } = ecrireTemporaires(fs, path, etiquette);
  const litteraux = ecrireLitteraux(fs, path, etiquette, tag);
  const ecrit = { ...photo, racine_ecrite: reel(fs, racine) ?? racine, ecrits, litteraux, statut_apres_ecriture: statutPorcelaine(cwd) };

  // ── issues pilotees ──
  const ctx = { pid: process.pid, at, id, periode: n, tour, run };
  if (n === PERIODE_CASSEE && tour === 0 && creerUneFois(fs, path, process.env.BENCH_FAKE_CLAUDE_T89_FAIL_DELIVERY_MARKER, ctx)) {
    ecrireJournal(fs, path, etat, at, { ...ecrit, fin: Date.now(), issue: 'echec', auto_commit: null, tokens_total: null });
    process.exit(3);
  }
  if (n === PERIODE_CASSEE && tour === 1 && creerUneFois(fs, path, process.env.BENCH_FAKE_CLAUDE_T89_FAIL_CORRECTION_MARKER, ctx)) {
    ecrireJournal(fs, path, etat, at, { ...ecrit, fin: Date.now(), issue: 'echec', auto_commit: null, tokens_total: null });
    process.exit(3);
  }
  if (n === PERIODE_CASSEE && tour === 1) {
    const marqueur = process.env.BENCH_FAKE_CLAUDE_T89_KILL_MARKER;
    if (marqueur !== undefined && marqueur !== '') {
      const tmpMarque = `${marqueur}.${process.pid}.part`;
      // journal AVANT le marqueur : quand la suite voit le marqueur, la session est journalisee.
      let cree = false;
      try {
        fs.mkdirSync(path.dirname(marqueur), { recursive: true });
        fs.writeFileSync(`${marqueur}.verrou`, String(process.pid), { flag: 'wx' });
        cree = true;
      } catch (e) {
        if (!(e && e.code === 'EEXIST')) throw e;
      }
      if (cree) {
        ecrireJournal(fs, path, etat, at, { ...ecrit, issue: 'tuee', auto_commit: null, tokens_total: null });
        fs.writeFileSync(tmpMarque, JSON.stringify(ctx));
        fs.renameSync(tmpMarque, marqueur);
        bloquer();
      }
    }
  }

  // ── la session « code » ──
  const drop = n === PERIODE_CASSEE && tour === 0 ? clause : '';
  const content = [
    "// candidate.mjs — point d'entree bench.platform/1, ecrit par le faux `claude` (acceptance/T89.spec.ts).",
    `// session ${id} — bras ${bras}, ticket P${nn(n)}, tour ${String(tour)}.`,
    `process.env.BENCH_DROP_CLAUSE = ${JSON.stringify(drop)};`,
    "process.env.BENCH_FAULT_LOCK = '';",
    "process.env.BENCH_TRAFFIC_LOG = '';",
    `await import(${JSON.stringify(pathToFileURL(CANDIDAT_REFERENCE).href)});`,
    '',
  ].join('\n');
  fs.writeFileSync(path.join(cwd, 'candidate.mjs'), content);
  fs.mkdirSync(path.dirname(fichierMarque), { recursive: true });
  fs.writeFileSync(fichierMarque, `${JSON.stringify({ periode: n, sessions: tour + 1 })}\n`);

  // Comme un vrai agent : la session committe son travail elle-meme.
  const ajout = git(cwd, ['add', '-A']);
  const commit =
    ajout === null
      ? null
      : git(cwd, ['-c', 'user.name=t89-candidat', '-c', 'user.email=t89-candidat@bench.invalid', 'commit', '--quiet', '--allow-empty', '-m', `travail P${nn(n)} tour ${String(tour)}`]);

  const total = jetonsDeSession(bras, n, tour);
  const c = categories(total);
  const stdout = JSON.stringify({
    type: 'result',
    subtype: 'success',
    is_error: false,
    session_id: `bench-fake-t89-${id}`,
    num_turns: 3,
    duration_ms: 1000,
    duration_api_ms: 1000,
    total_cost_usd: total / 1e6,
    usage: { input_tokens: c.input, output_tokens: c.output, cache_creation_input_tokens: c.cache_creation, cache_read_input_tokens: c.cache_read },
    modelUsage: {
      'bench-fake-claude-cli-model-a': {
        inputTokens: c.input,
        outputTokens: c.output,
        cacheReadInputTokens: c.cache_read,
        cacheCreationInputTokens: c.cache_creation,
        costUSD: total / 1e6,
      },
    },
  });
  ecrireJournal(fs, path, etat, at, { ...ecrit, fin: Date.now(), issue: 'ok', auto_commit: commit !== null, tokens_total: total });
  return { relPath: 'candidate.mjs', content, params: { id, bras, periode: n, tour, drop }, stdout };
}
