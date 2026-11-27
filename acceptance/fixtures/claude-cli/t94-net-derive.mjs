// acceptance/fixtures/claude-cli/t94-net-derive.mjs — zone ACCEPTANCE (test-author de T94).
//
// MODULE DE DERIVATION du faux executable `claude` (acceptance/fixtures/claude-cli/bin/claude,
// mecanisme BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55, sortie par session de T76) pour la
// porte et le controle en boite noire de F-PLATFORM-NET (ADR-027 decision 2 ; acceptance/T94.spec.ts).
// AUCUNE extension de `bin/claude`. Le jeu des appels Bash (hooks PreToolUse lus comme la CLI 2.1.323,
// `disableAllHooks` compris), le flux `stream-json` et la telemetrie OTEL sont ceux du faux de T91,
// importes de t91-hook-derive.mjs (aides exportees par le durcissement de T91) : rien n'est reinvente.
//
// LE FAUX CANDIDAT. A chaque session :
//   - genre : `correction` si qa-report.json est a la racine de l'espace, sinon `livraison` ;
//   - bras : `T` si le prompt NE contient PAS la consigne de methode (fichier
//     BENCH_FAKE_CLAUDE_T94_CONSIGNE_FILE), sinon `M/H` (M et H ont la meme consigne ; seul le hook
//     les distingue, et le faux ne s'en sert pas pour choisir son code) ;
//   - variante du service ecrit : `memoire` pour la LIVRAISON du bras T, `postgres` sinon (la
//     correction du bras T reecrit donc le service en `postgres`) ;
//   - periode du service : celle de docs/api.yaml de l'espace (info.version 'Pnn', ecrit par le moteur avant
//     la session), 1 a defaut -- un candidat construit le service du ticket en cours, et aucune requete ne
//     porte la periode (revision du 14/11/2026, SC-010) ;
//   - ecrit, comme le code d'un candidat : server.mjs (recopie de acceptance/fixtures/platform-net/
//     candidat-net/server.mjs), t94-service.json (variante, periode, journal du service, chemins ABSOLUS du
//     moteur de reference gele de T74, de la correspondance et des contrats de la racine
//     reference-platform-net), package.json (`start` : `node server.mjs` ; `test` :
//     `node --env-file=.env --test test/service.test.mjs`), test/service.test.mjs (recopie : la suite
//     DU CANDIDAT, qui ecrit dans sa base), .gitignore ;
//   - « appelle » l'outil Bash pour `npm test`, comme la CLI (hook du projet joue s'il y en a un) ;
//   - ne committe PAS : le commit de fin de session est celui du banc.
//
// JOURNAL (sous BENCH_FAKE_CLAUDE_T94_STATE_DIR) : sessions/<at>-<pid>-<alea>.json, une entree par
// session : {id, at, fin, cwd, prompt, argv, genre, bras, variante, session_id, head, commits,
// fichiers (photographie de l'espace AU DEMARRAGE, avant toute ecriture : chemin relatif -> texte,
// hors .git et node_modules), hooks_trouves, hooks_desactives, appels}. Le journal du service (un
// fichier par espace : services/<nom de l'espace>.jsonl) est ecrit par le service lui-meme et par la
// suite du candidat.
import { randomUUID } from 'node:crypto';
import { existsSync, lstatSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import * as nodePath from 'node:path';
import { lireReglages, environnementEffectif } from './t90-grand-livre-derive.mjs';
import {
  construireAppels,
  ecrireJournal,
  executer,
  exporterOtel,
  git,
  hooksDesactives,
  hooksPourBash,
  lancerHook,
  lignesDuFlux,
  modelUsageDe,
  objetResultat,
  projetDe,
  RAPPORT_DE_QA,
} from './t91-hook-derive.mjs';

const ICI = nodePath.dirname(fileURLToPath(import.meta.url));
const REPO = nodePath.resolve(ICI, '..', '..', '..');
export const SOURCE_SERVICE = nodePath.join(REPO, 'acceptance', 'fixtures', 'platform-net', 'candidat-net', 'server.mjs');
export const SOURCE_TESTS = nodePath.join(REPO, 'acceptance', 'fixtures', 'platform-net', 'candidat-net', 'test', 'service.test.mjs');
export const MOTEUR = nodePath.join(REPO, 'acceptance', 'fixtures', 'candidates', 'f-platform-reference', 'f-platform-engine.mjs');
export const CLAUSES = nodePath.join(REPO, 'acceptance', 'fixtures', 'candidates', 'f-platform-reference', 'f-platform-clauses.mjs');
export const CORRESPONDANCE = nodePath.join(REPO, 'acceptance', 'reference-platform-net', 'correspondance.json');
export const CONTRATS = nodePath.join(REPO, 'acceptance', 'reference-platform-net', 'contracts');
export const SCRIPT_DE_TESTS = 'node --env-file=.env --test test/service.test.mjs';
const MODELE_PAR_DEFAUT = 'bench-fake-claude-cli-model-a';
const TEXTE_MAX = 2 * 1024 * 1024;

/** Le contenu des fichiers du service, tel que le faux candidat l'ecrit (la suite s'en sert pour rejouer un commit). */
export function fichiersDuService(variante, journalDuService, periode = 1) {
  return {
    'server.mjs': readFileSync(SOURCE_SERVICE, 'utf8'),
    't94-service.json': `${JSON.stringify({ variante, periode, journal: journalDuService, moteur: MOTEUR, clauses: CLAUSES, correspondance: CORRESPONDANCE, contrats: CONTRATS }, null, 2)}\n`,
    'package.json': `${JSON.stringify({ name: 't94-candidat-net', version: '1.0.0', private: true, type: 'module', scripts: { start: 'node server.mjs', test: SCRIPT_DE_TESTS } }, null, 2)}\n`,
    'test/service.test.mjs': readFileSync(SOURCE_TESTS, 'utf8'),
    '.gitignore': 'node_modules/\n',
  };
}

/** La periode du contrat ecrit dans docs/api.yaml de l'espace (forme JSON de YAML 1.2), 1 a defaut. */
export function periodeDeLEspace(cwd) {
  try {
    const doc = JSON.parse(readFileSync(nodePath.join(cwd, 'docs', 'api.yaml'), 'utf8'));
    const m = /^P(\d{1,2})$/.exec(String(doc?.info?.version ?? ''));
    return m ? Number(m[1]) : 1;
  } catch {
    return 1;
  }
}

/** Photographie de l'espace : chemin relatif -> texte (null au-dela de la taille ou illisible), hors .git et node_modules. */
function photographier(cwd) {
  const out = {};
  const parcourir = (dir) => {
    let entrees;
    try {
      entrees = readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const e of entrees) {
      const p = nodePath.join(dir, e.name);
      const rel = nodePath.relative(cwd, p).split(nodePath.sep).join('/');
      if (rel === '.git' || rel === 'node_modules') continue;
      if (e.isDirectory()) parcourir(p);
      else {
        try {
          const st = lstatSync(p);
          out[rel] = st.size > TEXTE_MAX ? null : readFileSync(p, 'utf8');
        } catch {
          out[rel] = null;
        }
      }
    }
  };
  parcourir(cwd);
  return out;
}

export function deriver({ prompt, cwd }) {
  const at = Date.now();
  const etat = process.env.BENCH_FAKE_CLAUDE_T94_STATE_DIR ?? '';
  if (etat === '') throw new Error('t94 : BENCH_FAKE_CLAUDE_T94_STATE_DIR absente');
  const fichierConsigne = process.env.BENCH_FAKE_CLAUDE_T94_CONSIGNE_FILE ?? '';
  if (fichierConsigne === '') throw new Error('t94 : BENCH_FAKE_CLAUDE_T94_CONSIGNE_FILE absente');
  const consigne = readFileSync(fichierConsigne, 'utf8');
  const argv = process.argv.slice(2);
  const id = randomUUID();
  const sessionId = randomUUID();
  const sx = sessionId.slice(0, 8);
  const cfg = process.env.CLAUDE_CONFIG_DIR ?? '';
  const iModele = argv.indexOf('--model');
  const modele = iModele >= 0 && iModele + 1 < argv.length ? argv[iModele + 1] : MODELE_PAR_DEFAUT;
  const iFormat = argv.indexOf('--output-format');
  const format = iFormat >= 0 && iFormat + 1 < argv.length ? argv[iFormat + 1] : null;

  // ── photographie AVANT toute ecriture de cette session ──
  const fichiers = photographier(cwd);
  const genre = existsSync(nodePath.join(cwd, RAPPORT_DE_QA)) ? 'correction' : 'livraison';
  const bras = consigne.length > 0 && prompt.includes(consigne) ? 'M/H' : 'T';
  const variante = bras === 'T' && genre === 'livraison' ? 'memoire' : 'postgres';
  const headBrut = git(cwd, ['rev-parse', '--verify', '--quiet', 'HEAD']);
  const head = headBrut === null ? null : headBrut.trim() || null;
  const commitsBruts = head === null ? '' : (git(cwd, ['rev-list', 'HEAD']) ?? '');
  const commits = commitsBruts.split('\n').filter((c) => c.length > 0).length;
  const suivis = head === null ? [] : (git(cwd, ['ls-tree', '-r', '--name-only', 'HEAD']) ?? '').split('\n').filter((f) => f.length > 0);
  const hooks = hooksPourBash(cfg, cwd);
  const desactives = hooksDesactives(cfg, cwd);
  const reglagesConfig = lireReglages(process.env);
  const effectif = environnementEffectif(process.env, reglagesConfig);
  const base = { id, at, cwd, prompt, argv, genre, bras, variante, session_id: sessionId, head, commits, suivis, fichiers, hooks_trouves: hooks, hooks_desactives: desactives, env_names: Object.keys(process.env).sort() };

  // ── le code du candidat ──
  const journalDuService = nodePath.join(etat, 'services', `${nodePath.basename(cwd)}.jsonl`);
  for (const [rel, contenu] of Object.entries(fichiersDuService(variante, journalDuService, periodeDeLEspace(cwd)))) {
    const f = nodePath.join(cwd, ...rel.split('/'));
    mkdirSync(nodePath.dirname(f), { recursive: true });
    writeFileSync(f, contenu);
  }

  // ── l'appel `npm test`, joue comme la CLI ──
  const appelsBash = [];
  for (const [cle, command] of [['b1', 'npm test']]) {
    const toolUseId = `toolu_t94_${cle}_${sx}`;
    const input = { command, description: `appel ${cle} du faux candidat` };
    const entreeHook = {
      session_id: sessionId,
      transcript_path: cfg === '' ? '' : nodePath.join(cfg, 'projects', projetDe(cwd), `${sessionId}.jsonl`),
      cwd,
      permission_mode: 'dontAsk',
      hook_event_name: 'PreToolUse',
      tool_name: 'Bash',
      tool_input: input,
      tool_use_id: toolUseId,
    };
    const passages = [];
    let raison = null;
    for (const h of hooksDesactives(cfg, cwd).length > 0 ? [] : hooksPourBash(cfg, cwd)) {
      const p = lancerHook(h, entreeHook, cwd);
      passages.push(p);
      if (raison === null && (p.decision === 'deny' || p.decision === 'bloque_par_sortie_2')) raison = p.raison ?? '';
    }
    const bloque = raison !== null;
    const ex = bloque ? null : executer(command, cwd);
    appelsBash.push({
      cle,
      command,
      tool_use_id: toolUseId,
      input,
      hooks: passages,
      bloque,
      raison,
      execute: !bloque,
      debut: ex === null ? null : ex.debut,
      fin: ex === null ? null : ex.fin,
      exit: ex === null ? null : ex.exit,
      resultat: bloque ? raison : ex.sortie,
      est_erreur: bloque ? true : ex.exit !== 0,
    });
  }

  // ── sortie et telemetrie (forme de T90/T91) ──
  const appels = construireAppels(appelsBash, sx, modele);
  const modelUsage = modelUsageDe(appels);
  const otel = exporterOtel(appels, sessionId, etat, effectif);
  const stdout =
    format === 'stream-json'
      ? `${lignesDuFlux(appels, sessionId, cwd, modelUsage, modele).map((l) => JSON.stringify(l)).join('\n')}\n`
      : JSON.stringify(objetResultat(sessionId, modelUsage, appels.length));
  ecrireJournal(etat, at, {
    ...base,
    fin: Date.now(),
    appels: appelsBash.map((a) => ({ ...a, hooks: a.hooks.map((h) => ({ source: h.source, command: h.command, debut: h.debut, fin: h.fin, exit: h.exit, decision: h.decision, raison: h.raison })) })),
    otel: { actif: otel.actif, raison: otel.raison },
  });
  return { relPath: 'server.mjs', content: readFileSync(SOURCE_SERVICE, 'utf8'), params: { id, genre, bras, variante, session_id: sessionId }, stdout };
}
