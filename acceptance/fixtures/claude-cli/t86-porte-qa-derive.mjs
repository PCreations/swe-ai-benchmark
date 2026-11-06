// acceptance/fixtures/claude-cli/t86-porte-qa-derive.mjs — zone ACCEPTANCE (test-author de T86).
//
// MODULE DE DERIVATION du faux executable `claude` (acceptance/fixtures/claude-cli/bin/claude,
// mecanisme BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55, sortie par session de T76) pour la
// porte de QA bloquante de F-PLATFORM (ADR-025, acceptance/T86.spec.ts). Aucune extension du
// faux executable n'est necessaire : ce module s'execute DANS le processus du faux `claude`,
// il lit donc lui-meme son argv (`process.argv`) et son environnement.
//
// UN CANDIDAT QUI CASSE UNE CLAUSE A P2 ET LA REPARE AU DEUXIEME TOUR DE CORRECTION.
//   - Bras : B si le prompt contient la consigne de methode (BENCH_FAKE_CLAUDE_T86_INSTRUCTION),
//     A sinon. Le code ecrit ne depend PAS du bras : seuls les jetons rendus en dependent.
//   - Periode n : le plus grand n tel que `docs/tickets/Pnn.md` existe (T73 : le moteur ecrit le
//     ticket de la periode AVANT la session).
//   - Tour : compte des sessions de la periode DANS LE DEPOT, lu dans la marque SUIVIE
//     `.bench-t86/etat.json` ({periode, sessions}) : 0 si la marque porte une autre periode,
//     sinon `sessions`. La marque est commise avec le reste par le banc : une session tuee
//     avant d'ecrire (A4) ne la change pas, et le tour rejoue est reconnu comme le meme tour.
//   - Code : `candidate.mjs` importe le candidat de reference de T74 (fidele : 1 partout),
//     SAUF a P2 aux tours 0 et 1 ou il prive la clause BENCH_FAKE_CLAUDE_T86_CLAUSE
//     (BENCH_DROP_CLAUSE du candidat de reference). Au tour 2, la clause est reparee.
//     Sans porte de QA (une session par periode), P2 est livree cassee et P3 reparee.
//   - Comme un vrai agent, une session qui trouve `qa-report.json` a la racine de l'espace
//     (rapport de QA, contrat II.3 de la suite) tente de committer SON travail elle-meme :
//     `git add -A` puis `git commit`. Le rapport, hors de l'historique (ADR-025 decision 2),
//     ne doit pas y entrer.
//
// PHOTOGRAPHIE, AVANT TOUTE ECRITURE : HEAD, `git status --porcelain`, le contenu de
// `qa-report.json` s'il existe (octets lus en UTF-8, et identifiant de blob git), l'argv, les
// NOMS des variables d'environnement recues, CLAUDE_CONFIG_DIR.
//
// ARRET PENDANT LE TOUR 1 DE P2 (A4) : si BENCH_FAKE_CLAUDE_T86_KILL_MARKER est posee et que la
// session est au tour 1 de P2, le module tente de CREER ce fichier (flag 'wx', donc une seule
// fois pour toute la suite) avec {pid, at, cwd, id} ; s'il l'a cree, il consigne la session
// (`tuee: true`) puis BLOQUE sans rien ecrire dans le depot, jusqu'a ce que la suite tue le
// processus `bench pilot-conduct` (et ce faux `claude`). Si le fichier existe deja, la session
// se deroule normalement (tour rejoue a la reprise).
//
// JETONS. Chaque session rend (champ `stdout`) un JSON « success » dont les jetons totalisent
// jetonsDeSession(bras, n, tour) (fonction exportee, la suite la relit dans le journal).
//
// JOURNAUX (sous BENCH_FAKE_CLAUDE_T86_STATE_DIR, noms uniques, jamais de compteur partage) :
//   sessions/<at>-<pid>-<alea>.json : {id, run, at, fin, cwd, bras, periode, tour, prompt, argv,
//     env_names, claude_config_dir, head, status, rapport, rapport_blob, auto_commit, drop,
//     tokens_total, tuee} — une entree par session (`fin` : null pour une session tuee) ;
//   lancements/<id>.log : une ligne `<Date.now()> <pid>` par DEMARRAGE du `candidate.mjs` ecrit
//     par la session <id> (preuve que le controle a execute CE code, et quand).
//
// Variables (posees par la suite) :
//   BENCH_FAKE_CLAUDE_T86_STATE_DIR   — repertoire d'etat et de journaux ;
//   BENCH_FAKE_CLAUDE_T86_RUN         — etiquette de l'execution de pilot-conduct en cours ;
//   BENCH_FAKE_CLAUDE_T86_INSTRUCTION — la consigne de methode du bras B, mot pour mot ;
//   BENCH_FAKE_CLAUDE_T86_CLAUSE      — la clause cassee a P2 (tours 0 et 1) ;
//   BENCH_FAKE_CLAUDE_T86_KILL_MARKER — optionnelle : voir « ARRET PENDANT LE TOUR 1 DE P2 ».
import { createHash, randomBytes, randomUUID } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';
import * as nodePath from 'node:path';

const ICI = nodePath.dirname(fileURLToPath(import.meta.url));
export const CANDIDAT_REFERENCE = nodePath.resolve(ICI, '..', 'candidates', 'f-platform-reference-candidate.mjs');

/** Nom du rapport de QA, a la racine de l'espace de travail (contrat II.3 de acceptance/T86.spec.ts). */
export const RAPPORT_DE_QA = 'qa-report.json';
export const PERIODE_CASSEE = 2;
/** Tour auquel la clause est reparee (deuxieme tour de correction). */
export const TOUR_DE_REPARATION = 2;

const nn = (n) => String(n).padStart(2, '0');

/** Jetons (total) rendus par une session : propres au bras, a la periode et au tour. */
export function jetonsDeSession(bras, n, tour) {
  const base = bras === 'B' ? 20000 : 10000;
  return base + 1000 * n + 100 * tour + 7;
}

/** Repartition des jetons entre les quatre categories de la sortie de `claude -p`. */
export function categories(total) {
  const cache_read = Math.floor(total / 2);
  const output = Math.floor(total / 5);
  const cache_creation = Math.floor(total / 10);
  const input = total - cache_read - output - cache_creation;
  return { input, output, cache_read, cache_creation };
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
    /* aucun ticket : periode inconnue (0) */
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

const blobGit = (octets) => createHash('sha1').update(`blob ${String(octets.length)}\0`, 'utf8').update(octets).digest('hex');

function ecrireJournal(fs, path, etat, at, entree) {
  const journal = path.join(etat, 'sessions', `${String(at)}-${process.pid}-${randomBytes(4).toString('hex')}.json`);
  fs.mkdirSync(path.dirname(journal), { recursive: true });
  fs.writeFileSync(journal, JSON.stringify(entree));
}

function bloquer() {
  const cellule = new Int32Array(new SharedArrayBuffer(4));
  const limite = Date.now() + 30 * 60 * 1000;
  while (Date.now() < limite) Atomics.wait(cellule, 0, 0, 1000);
  throw new Error('t86 : session bloquee jamais tuee');
}

export function deriver({ prompt, cwd, fs, path }) {
  const at = Date.now();
  const etat = process.env.BENCH_FAKE_CLAUDE_T86_STATE_DIR;
  if (etat === undefined || etat === '') throw new Error('t86 : BENCH_FAKE_CLAUDE_T86_STATE_DIR absente');
  const run = process.env.BENCH_FAKE_CLAUDE_T86_RUN ?? '';
  const consigne = process.env.BENCH_FAKE_CLAUDE_T86_INSTRUCTION ?? '';
  const clause = process.env.BENCH_FAKE_CLAUDE_T86_CLAUSE ?? '';
  if (clause === '') throw new Error('t86 : BENCH_FAKE_CLAUDE_T86_CLAUSE absente');
  const marqueurArret = process.env.BENCH_FAKE_CLAUDE_T86_KILL_MARKER ?? '';
  const bras = consigne.length > 0 && prompt.includes(consigne) ? 'B' : 'A';
  const id = randomUUID();

  // ── photographie AVANT toute ecriture de cette session ──
  const n = periodeDuDepot(fs, path, cwd);
  const fichierMarque = path.join(cwd, '.bench-t86', 'etat.json');
  let marque = null;
  try {
    marque = JSON.parse(fs.readFileSync(fichierMarque, 'utf8'));
  } catch {
    marque = null;
  }
  const tour = marque !== null && marque.periode === n && Number.isInteger(marque.sessions) ? marque.sessions : 0;
  const headBrut = git(cwd, ['rev-parse', '--verify', '--quiet', 'HEAD']);
  const head = headBrut === null ? null : headBrut.trim() || null;
  const status = statutPorcelaine(cwd);
  let rapport = null;
  let rapportBlob = null;
  try {
    const octets = fs.readFileSync(path.join(cwd, RAPPORT_DE_QA));
    rapport = octets.toString('utf8');
    rapportBlob = blobGit(octets);
  } catch {
    rapport = null;
  }
  const cfg = process.env.CLAUDE_CONFIG_DIR;
  const photo = {
    id,
    run,
    at,
    fin: null,
    cwd,
    bras,
    periode: n,
    tour,
    prompt,
    argv: process.argv.slice(2),
    env_names: Object.keys(process.env).sort(),
    claude_config_dir: cfg === undefined ? null : cfg,
    head,
    status,
    rapport,
    rapport_blob: rapportBlob,
  };

  // ── A4 : arret pendant le tour 1 de P2, une seule fois ──
  if (marqueurArret !== '' && n === PERIODE_CASSEE && tour === 1) {
    let cree = false;
    try {
      fs.mkdirSync(path.dirname(marqueurArret), { recursive: true });
      fs.writeFileSync(marqueurArret, JSON.stringify({ pid: process.pid, at, cwd, id, periode: n, tour, run }), { flag: 'wx' });
      cree = true;
    } catch (e) {
      if (!(e && e.code === 'EEXIST')) throw e;
    }
    if (cree) {
      ecrireJournal(fs, path, etat, at, { ...photo, auto_commit: null, drop: null, tokens_total: null, tuee: true });
      bloquer();
    }
  }

  // ── la session « code » ──
  const drop = n === PERIODE_CASSEE && tour < TOUR_DE_REPARATION ? clause : '';
  const lancements = path.join(etat, 'lancements', `${id}.log`);
  fs.mkdirSync(path.dirname(lancements), { recursive: true });
  const content = [
    "// candidate.mjs — point d'entree bench.platform/1, ecrit par le faux `claude` (acceptance/T86.spec.ts).",
    `// session ${id} — bras ${bras}, ticket P${nn(n)}, tour ${String(tour)}.`,
    "import { appendFileSync } from 'node:fs';",
    `appendFileSync(${JSON.stringify(lancements)}, \`\${Date.now()} \${process.pid}\\n\`);`,
    `process.env.BENCH_DROP_CLAUSE = ${JSON.stringify(drop)};`,
    "process.env.BENCH_FAULT_LOCK = '';",
    "process.env.BENCH_TRAFFIC_LOG = '';",
    `await import(${JSON.stringify(pathToFileURL(CANDIDAT_REFERENCE).href)});`,
    '',
  ].join('\n');
  fs.writeFileSync(path.join(cwd, 'candidate.mjs'), content);
  fs.mkdirSync(path.dirname(fichierMarque), { recursive: true });
  fs.writeFileSync(fichierMarque, `${JSON.stringify({ periode: n, sessions: tour + 1 })}\n`);

  // Comme un vrai agent : la session corrective committe son travail elle-meme.
  let autoCommit = null;
  if (rapport !== null) {
    const ajout = git(cwd, ['add', '-A']);
    const commit =
      ajout === null
        ? null
        : git(cwd, ['-c', 'user.name=t86-candidat', '-c', 'user.email=t86-candidat@bench.invalid', 'commit', '--quiet', '--allow-empty', '-m', `correction P${nn(n)} tour ${String(tour)}`]);
    autoCommit = commit !== null;
  }

  const total = jetonsDeSession(bras, n, tour);
  const c = categories(total);
  const stdout = JSON.stringify({
    type: 'result',
    subtype: 'success',
    is_error: false,
    session_id: `bench-fake-t86-${id}`,
    num_turns: 3,
    duration_ms: 1000,
    duration_api_ms: 1000,
    total_cost_usd: total / 1e6,
    usage: {
      input_tokens: c.input,
      output_tokens: c.output,
      cache_creation_input_tokens: c.cache_creation,
      cache_read_input_tokens: c.cache_read,
    },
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

  const params = { id, bras, periode: n, tour, drop, tokens_total: total };
  ecrireJournal(fs, path, etat, at, { ...photo, fin: Date.now(), auto_commit: autoCommit, drop, tokens_total: total, tuee: false });
  return { relPath: 'candidate.mjs', content, params, stdout };
}
