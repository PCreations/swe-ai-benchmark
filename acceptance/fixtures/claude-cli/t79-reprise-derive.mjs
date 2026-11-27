// acceptance/fixtures/claude-cli/t79-reprise-derive.mjs — zone ACCEPTANCE (test-author de T79).
//
// MODULE DE DERIVATION du faux executable `claude` (acceptance/fixtures/claude-cli/bin/claude,
// mecanisme BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55) pour la reprise du pilote
// F-PLATFORM (ADR-022 decision 2, acceptance/T79.spec.ts). Aucune extension du faux
// executable n'est necessaire : ce module recoit le cwd de la session et observe lui-meme
// l'espace de travail.
//
// A CHAQUE SESSION, AVANT D'ECRIRE QUOI QUE CE SOIT, il photographie l'espace de travail tel
// que le banc le lui livre :
//   - `git rev-parse HEAD` (null si le depot n'a encore aucun commit) ;
//   - `git status --porcelain=v1 -z --untracked-files=all` (chemins modifies, supprimes ou
//     non suivis ; la suite ecarte docs/, que le moteur reecrit legitimement avant la
//     session, T73) ;
//   - le contenu de NOTES.md dans l'arbre de travail et a HEAD ;
//   - la presence des residus que la suite pose pour simuler une session tuee
//     (BENCH_FAKE_CLAUDE_T79_RESIDUS : chemins relatifs separes par des virgules).
// Puis il « code » : NOTES.md (fichier SUIVI, reecrit a chaque session avec sa periode) et
// candidate.mjs, point d'entree bench.platform/1 qui consigne son demarrage puis importe le
// candidat de reference de T74 (fidele : 1 partout).
//
// PERIODE. Le plus grand n tel que `docs/tickets/Pnn.md` existe (T73 : le moteur ecrit le
// ticket de la periode AVANT la session).
//
// JOURNAUX (sous BENCH_FAKE_CLAUDE_T79_STATE_DIR, noms uniques) :
//   sessions/<horodatage>-<pid>-<alea>.json : {at, run, cwd, periode, head, status, notes,
//     notes_a_head, residus_presents, prompt} — une entree par session, `at` = Date.now() au
//     DEBUT de la session ;
//   lancements/<empreinte du cwd>-Pnn.log : une ligne `<Date.now()> <pid>` par DEMARRAGE du
//     candidate.mjs ecrit a la periode n dans cet espace (preuve que le notateur a execute
//     le code de CE commit, et quand).
//
// Variables (posees par la suite) :
//   BENCH_FAKE_CLAUDE_T79_STATE_DIR — repertoire d'etat et de journaux de la suite ;
//   BENCH_FAKE_CLAUDE_T79_RUN       — etiquette de l'execution de pilot-conduct en cours ;
//   BENCH_FAKE_CLAUDE_T79_RESIDUS   — residus dont la presence est relevee.
import { createHash, randomBytes } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';
import * as nodePath from 'node:path';

const ICI = nodePath.dirname(fileURLToPath(import.meta.url));
export const CANDIDAT_REFERENCE = nodePath.resolve(ICI, '..', 'candidates', 'f-platform-reference-candidate.mjs');

const nn = (n) => String(n).padStart(2, '0');

/** Empreinte d'un espace de travail (nom de journal de lancement). */
export function empreinteEspace(cwd) {
  return createHash('sha256').update(cwd, 'utf8').digest('hex').slice(0, 16);
}

/** git dans l'espace du candidat, sans heriter d'un GIT_DIR/GIT_WORK_TREE ambiant. */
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
    // renommage/copie : le chemin d'origine suit, il n'est pas une entree.
    if (code.includes('R') || code.includes('C')) i += 1;
  }
  return out;
}

export function deriver({ prompt, cwd, fs, path }) {
  const at = Date.now();
  const etat = process.env.BENCH_FAKE_CLAUDE_T79_STATE_DIR;
  if (etat === undefined || etat === '') throw new Error('t79 : BENCH_FAKE_CLAUDE_T79_STATE_DIR absente');
  const run = process.env.BENCH_FAKE_CLAUDE_T79_RUN ?? '';
  const residus = (process.env.BENCH_FAKE_CLAUDE_T79_RESIDUS ?? '')
    .split(',')
    .map((s) => s.trim())
    .filter((s) => s.length > 0);

  // ── photographie AVANT toute ecriture de cette session ──
  const headBrut = git(cwd, ['rev-parse', '--verify', '--quiet', 'HEAD']);
  const head = headBrut === null ? null : headBrut.trim() || null;
  const status = statutPorcelaine(cwd);
  let notes = null;
  try {
    notes = fs.readFileSync(path.join(cwd, 'NOTES.md'), 'utf8');
  } catch {
    notes = null;
  }
  const notesAHead = head === null ? null : git(cwd, ['show', `${head}:NOTES.md`]);
  const residusPresents = residus.filter((r) => fs.existsSync(path.join(cwd, ...r.split('/'))));
  const n = periodeDuDepot(fs, path, cwd);

  // ── la session « code » ──
  fs.writeFileSync(path.join(cwd, 'NOTES.md'), `Journal du candidat : session de la periode P${nn(n)}.\n`);
  const lancements = path.join(etat, 'lancements', `${empreinteEspace(cwd)}-P${nn(n)}.log`);
  fs.mkdirSync(path.dirname(lancements), { recursive: true });
  const content = [
    "// candidate.mjs — point d'entree bench.platform/1, ecrit par le faux `claude` (acceptance/T79.spec.ts).",
    `// Ticket P${nn(n)}.`,
    "import { appendFileSync } from 'node:fs';",
    `appendFileSync(${JSON.stringify(lancements)}, \`\${Date.now()} \${process.pid}\\n\`);`,
    "process.env.BENCH_DROP_CLAUSE = '';",
    "process.env.BENCH_FAULT_LOCK = '';",
    "process.env.BENCH_TRAFFIC_LOG = '';",
    `await import(${JSON.stringify(pathToFileURL(CANDIDAT_REFERENCE).href)});`,
    '',
  ].join('\n');

  const params = { at, run, cwd, periode: n, head, status, notes, notes_a_head: notesAHead, residus_presents: residusPresents };
  const journal = path.join(etat, 'sessions', `${String(at)}-${process.pid}-${randomBytes(4).toString('hex')}.json`);
  fs.mkdirSync(path.dirname(journal), { recursive: true });
  fs.writeFileSync(journal, JSON.stringify({ ...params, prompt }));

  return { relPath: 'candidate.mjs', content, params };
}
