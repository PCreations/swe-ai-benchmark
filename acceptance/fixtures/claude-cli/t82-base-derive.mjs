// acceptance/fixtures/claude-cli/t82-base-derive.mjs — zone ACCEPTANCE (test-author de T82).
//
// MODULE DE DERIVATION du faux executable `claude` (acceptance/fixtures/claude-cli/bin/claude,
// mecanisme BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55, sortie par session de T76) pour
// les trajectoires F-PLATFORM parties d'une BASE GELEE (ADR-024 decision 1,
// acceptance/T82.spec.ts). Aucune extension du faux executable n'est necessaire.
//
// Il sert deux usages, tous deux ecrits ici pour que la suite n'ait AUCUNE valeur attendue a
// inventer :
//
// 1. LES BASES. `ecrireBase(bras, jeton, dir)` ecrit dans `dir` les fichiers du depot de depart
//    d'un bras (`fichiersDeBase`) : un `candidate.mjs` fidele (candidat de reference de T74), le
//    code du bras « a P12 » (meme generateur que les sessions), un module imbrique, un
//    `docs/spec.md` perime (le moteur le REMPLACE a P13), un document de fond
//    `docs/modules/fond.md` (le moteur n'y touche pas : il doit survivre), et deux marques
//    portant le bras et un JETON propre a l'execution de la suite (BASE.md,
//    .bench-t82/base.json). Les deux bras ont donc des bases distinctes, et distinctes d'une
//    execution a l'autre.
//
// 2. LES SESSIONS. A chaque session, AVANT d'ecrire quoi que ce soit, il photographie l'espace
//    que le banc lui livre :
//      - `git rev-parse HEAD` (null si aucun commit) ;
//      - `git status --porcelain=v1 -z --untracked-files=all` ;
//      - les fichiers SUIVIS (`git ls-files`) et NON SUIVIS non ignores
//        (`git ls-files --others --exclude-standard`) ;
//      - pour chacun de ces fichiers present sur disque, son identifiant de blob git
//        (sha1 de « blob <taille>\0<octets> », celui que `git ls-tree` donne d'un commit).
//    Puis il « code » :
//      - SI la variable BENCH_FAKE_CLAUDE_T82_BASES est posee (trajectoire TEMOIN partie de P1)
//        ET que la periode est P12 : il MATERIALISE EXACTEMENT la base de son bras — tout
//        fichier hors .git est retire, puis les fichiers de la base sont ecrits ; le commit de
//        P12 du temoin est donc la base, et son depot au debut de P13 celui de la base ;
//      - sinon : le code du bras a la periode n (bras A : un module qui grossit ; bras B : un
//        module et un fichier de tests par ticket), NOTES.md, et `candidate.mjs`, qui pose
//        BENCH_DROP_CLAUSE puis importe le candidat de reference de T74. Le bras A PRIVE la
//        clause P6.R2 a partir de P13 (CLAUSE_PRIVEE, PERIODE_DE_PRIVATION) : une clause active
//        et satisfaite avant P13, non satisfaite ensuite — une REGRESSION des P13 pour une
//        trajectoire partie de P1. La base, elle, est fidele (1 partout a P12).
//    Le code ecrit a la periode n ne depend que du bras et de n : une trajectoire partie de la
//    base a P13 et le temoin parti de P1 ecrivent les memes fichiers de P13 a P24.
//
// BRAS. `B` si le prompt contient la consigne de methode (BENCH_FAKE_CLAUDE_T82_INSTRUCTION,
// mot pour mot celle que le manifeste declare pour le bras B), sinon `A` (comme T76).
//
// PERIODE. Le plus grand n tel que `docs/tickets/Pnn.md` existe (T73 : le moteur ecrit le ticket
// de la periode AVANT la session). Une base ne porte aucun ticket.
//
// JOURNAUX (sous BENCH_FAKE_CLAUDE_T82_STATE_DIR, noms uniques) :
//   sessions/<horodatage>-<pid>-<alea>.json : {at, run, cwd, bras, periode, head, status,
//     tracked, untracked, blobs, materialise} — une entree par session, `at` = Date.now() au
//     DEBUT de la session.
//
// Variables (posees par la suite) :
//   BENCH_FAKE_CLAUDE_T82_STATE_DIR   — repertoire d'etat et de journaux de la suite ;
//   BENCH_FAKE_CLAUDE_T82_RUN         — etiquette de l'execution de pilot-conduct en cours ;
//   BENCH_FAKE_CLAUDE_T82_INSTRUCTION — la consigne de methode du bras B, mot pour mot ;
//   BENCH_FAKE_CLAUDE_T82_BASES       — (temoin seulement) JSON {"A": dir, "B": dir} des
//                                       fichiers de la base de chaque bras.
import { createHash, randomBytes } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import * as nodeFs from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';
import * as nodePath from 'node:path';

const ICI = nodePath.dirname(fileURLToPath(import.meta.url));
export const CANDIDAT_REFERENCE = nodePath.resolve(ICI, '..', 'candidates', 'f-platform-reference-candidate.mjs');

export const CLAUSE_PRIVEE = 'P6.R2';
export const PERIODE_DE_PRIVATION = 13;
export const PERIODE_DE_LA_BASE = 12;

const nn = (n) => String(n).padStart(2, '0');

/** Identifiant de blob git d'un contenu (celui de `git ls-tree`). */
export function blobGit(octets) {
  const b = Buffer.isBuffer(octets) ? octets : Buffer.from(octets, 'utf8');
  return createHash('sha1').update(`blob ${String(b.length)}\0`, 'utf8').update(b).digest('hex');
}

/* ─────────────────────────────────────────────────────────── code d'un bras */

function codeDuBras(bras, n) {
  const fichiers = {};
  if (bras === 'B') {
    for (let q = 1; q <= n; q += 1) {
      const t = `P${nn(q)}`;
      fichiers[`src/${t.toLowerCase()}.mjs`] = [
        `// Ticket ${t} : une regle, une responsabilite par fonction.`,
        `export function montant${t}(prix, quantite) {`,
        `  return prix * quantite + ${q};`,
        '}',
        '',
      ].join('\n');
      fichiers[`tests/${t.toLowerCase()}.test.mjs`] = [
        "import { test } from 'node:test';",
        "import assert from 'node:assert/strict';",
        `import { montant${t} } from '../src/${t.toLowerCase()}.mjs';`,
        '',
        `test('${t} : une place', () => {`,
        `  assert.equal(montant${t}(${q + 1}, 1), ${q + 1 + q});`,
        '});',
        '',
      ].join('\n');
    }
  } else {
    const lignes = ['// Application de reservation : tout est ici.', 'export function handle(op, args) {'];
    for (let q = 1; q <= n; q += 1) {
      lignes.push(
        `  if (op === 'op_${nn(q)}') {`,
        '    let total = 0;',
        "    for (const item of args.items || []) { if (item.kind === 'seat') { total += item.price * item.qty; } }",
        '    return { ok: true, total };',
        '  }',
      );
    }
    lignes.push("  return { ok: false, error: 'UNKNOWN_OPERATION' };", '}', '');
    fichiers['src/app.mjs'] = lignes.join('\n');
  }
  return fichiers;
}

function candidat(entete, privation) {
  return [
    `// candidate.mjs — point d'entree bench.platform/1 (acceptance/T82.spec.ts). ${entete}`,
    `process.env.BENCH_DROP_CLAUSE = ${JSON.stringify(privation)};`,
    "process.env.BENCH_FAULT_LOCK = '';",
    "process.env.BENCH_TRAFFIC_LOG = '';",
    `await import(${JSON.stringify(pathToFileURL(CANDIDAT_REFERENCE).href)});`,
    '',
  ].join('\n');
}

/** Les fichiers de la base gelee d'un bras : chemin relatif (separateur /) -> contenu. */
export function fichiersDeBase(bras, jeton) {
  return {
    ...codeDuBras(bras, PERIODE_DE_LA_BASE),
    'candidate.mjs': candidat(`Base gelee du bras ${bras} (jeton ${jeton}).`, ''),
    'lib/outils/format.mjs': `// Utilitaire de la base du bras ${bras}.\nexport const formater = (x) => \`[${bras}] \${String(x)}\`;\n`,
    'BASE.md': `# Base gelee T82\n\nBras ${bras}, jeton ${jeton}.\n`,
    '.bench-t82/base.json': `${JSON.stringify({ bras, jeton })}\n`,
    'docs/spec.md': `# Spec PERIMEE de la base du bras ${bras}\n\nLe moteur reecrit ce fichier a P13.\n`,
    'docs/modules/fond.md': `# Module de fond (base du bras ${bras}, jeton ${jeton})\n\nLe moteur n'ecrit jamais ce fichier.\n`,
  };
}

/** Ecrit les fichiers de la base d'un bras dans `dir` ; rend la liste triee des chemins. */
export function ecrireBase(bras, jeton, dir) {
  const fichiers = fichiersDeBase(bras, jeton);
  for (const [rel, contenu] of Object.entries(fichiers)) {
    const cible = nodePath.join(dir, ...rel.split('/'));
    nodeFs.mkdirSync(nodePath.dirname(cible), { recursive: true });
    nodeFs.writeFileSync(cible, contenu);
  }
  return Object.keys(fichiers).sort();
}

/* ───────────────────────────────────────────────────────── photographie */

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

const listeZ = (brut) => (brut === null ? null : brut.split('\0').filter((s) => s.length > 0).sort());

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

function photographier(fs, path, cwd) {
  const headBrut = git(cwd, ['rev-parse', '--verify', '--quiet', 'HEAD']);
  const head = headBrut === null ? null : headBrut.trim() || null;
  const tracked = listeZ(git(cwd, ['ls-files', '-z'])) ?? [];
  const untracked = listeZ(git(cwd, ['ls-files', '-z', '--others', '--exclude-standard'])) ?? [];
  const blobs = {};
  for (const rel of [...new Set([...tracked, ...untracked])]) {
    try {
      const p = path.join(cwd, ...rel.split('/'));
      if (fs.lstatSync(p).isFile()) blobs[rel] = blobGit(fs.readFileSync(p));
    } catch {
      /* suivi mais absent du disque : pas de blob */
    }
  }
  return { head, status: statutPorcelaine(cwd), tracked, untracked, blobs };
}

/* ───────────────────────────────────────────────────────────── derivation */

function viderHorsGit(fs, path, cwd) {
  for (const e of fs.readdirSync(cwd)) {
    if (e === '.git') continue;
    fs.rmSync(path.join(cwd, e), { recursive: true, force: true });
  }
}

function copierArbre(fs, path, src, dst) {
  for (const e of fs.readdirSync(src, { withFileTypes: true })) {
    const a = path.join(src, e.name);
    const b = path.join(dst, e.name);
    if (e.isDirectory()) {
      fs.mkdirSync(b, { recursive: true });
      copierArbre(fs, path, a, b);
    } else if (e.isFile()) {
      fs.mkdirSync(path.dirname(b), { recursive: true });
      fs.copyFileSync(a, b);
    }
  }
}

export function deriver({ prompt, cwd, fs, path }) {
  const at = Date.now();
  const etat = process.env.BENCH_FAKE_CLAUDE_T82_STATE_DIR;
  if (etat === undefined || etat === '') throw new Error('t82 : BENCH_FAKE_CLAUDE_T82_STATE_DIR absente');
  const run = process.env.BENCH_FAKE_CLAUDE_T82_RUN ?? '';
  const consigne = process.env.BENCH_FAKE_CLAUDE_T82_INSTRUCTION;
  const bras = typeof consigne === 'string' && consigne.length > 0 && prompt.includes(consigne) ? 'B' : 'A';
  const n = periodeDuDepot(fs, path, cwd);

  // ── photographie AVANT toute ecriture de cette session ──
  const photo = photographier(fs, path, cwd);

  // ── la session « code » ──
  let materialise = false;
  let relPath = 'candidate.mjs';
  let content;
  const basesBrut = process.env.BENCH_FAKE_CLAUDE_T82_BASES;
  if (basesBrut !== undefined && basesBrut !== '' && n === PERIODE_DE_LA_BASE) {
    const bases = JSON.parse(basesBrut);
    const dir = bases[bras];
    if (typeof dir !== 'string' || !fs.existsSync(dir)) throw new Error(`t82 : base du bras ${bras} introuvable (${String(dir)})`);
    viderHorsGit(fs, path, cwd);
    copierArbre(fs, path, dir, cwd);
    content = fs.readFileSync(path.join(dir, 'candidate.mjs'), 'utf8');
    materialise = true;
  } else {
    for (const [rel, contenu] of Object.entries(codeDuBras(bras, n))) {
      const cible = path.join(cwd, ...rel.split('/'));
      fs.mkdirSync(path.dirname(cible), { recursive: true });
      fs.writeFileSync(cible, contenu);
    }
    fs.writeFileSync(path.join(cwd, 'NOTES.md'), `Journal du candidat : bras ${bras}, session de la periode P${nn(n)}.\n`);
    const privation = bras === 'A' && n >= PERIODE_DE_PRIVATION ? CLAUSE_PRIVEE : '';
    content = candidat(`Bras ${bras}, ticket P${nn(n)}.`, privation);
  }

  const f = 10 + n + (bras === 'B' ? 20 : 0);
  const stdout = JSON.stringify({
    type: 'result',
    subtype: 'success',
    is_error: false,
    session_id: `bench-fake-t82-${bras}-P${nn(n)}-${randomBytes(3).toString('hex')}`,
    num_turns: f,
    duration_ms: 1500 * f,
    duration_api_ms: 1500 * f,
    total_cost_usd: f / 1000,
    usage: {
      input_tokens: 1000 * f,
      output_tokens: 300 * f,
      cache_creation_input_tokens: 200 * f,
      cache_read_input_tokens: 5000 * f,
    },
    modelUsage: {
      'bench-fake-claude-cli-model-a': {
        inputTokens: 1000 * f,
        outputTokens: 300 * f,
        cacheReadInputTokens: 5000 * f,
        cacheCreationInputTokens: 200 * f,
        costUSD: f / 1000,
      },
    },
  });

  const params = { at, run, cwd, bras, periode: n, materialise, ...photo };
  const journal = path.join(etat, 'sessions', `${String(at)}-${process.pid}-${randomBytes(4).toString('hex')}.json`);
  fs.mkdirSync(path.dirname(journal), { recursive: true });
  fs.writeFileSync(journal, JSON.stringify(params));

  return { relPath, content, params: { run, bras, periode: n, materialise }, stdout };
}
