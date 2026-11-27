// acceptance/fixtures/T96/t96-garde-fou-derive.mjs — zone ACCEPTANCE (test-author de T96).
//
// MODULE DE DERIVATION du faux executable `claude` (acceptance/fixtures/claude-cli/bin/claude,
// mecanisme BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55, sortie par session de T76) pour le
// garde-fou par periode des bras Haiku 5.5 (ADR-028, acceptance/T96.spec.ts). AUCUNE extension de
// `bin/claude`. Le flux `stream-json` et la telemetrie OTEL `api_request` sont ceux du faux de T91
// (aides exportees de acceptance/fixtures/claude-cli/t91-hook-derive.mjs), donc le grand livre de
// T90 (`bench_token_ledger`) recoit exactement les appels que ce module fabrique : rien n'est
// reinvente.
//
// LE FAUX CANDIDAT (plan JSON pose par la suite, BENCH_FAKE_CLAUDE_T96_PLAN) :
//   - trajectoire : le NOM du repertoire de l'espace (cwd), que le banc derive de la cle de
//     trajectoire (sha256, 24 premiers caracteres hexadecimaux) ; la suite le recalcule et
//     indexe le plan par lui (`plan.trajectories[<nom>]`) ;
//   - periode n : le plus grand n tel que `docs/tickets/Pnn.md` existe (T73, comme T86) ;
//   - tour : compte des sessions de la periode DANS LE DEPOT, lu dans la marque SUIVIE
//     `.bench-t96/etat.json` ({periode, sessions}), comme T86 ;
//   - code : `candidate.mjs` importe le candidat de reference de T74 (fidele), SAUF quand
//     tour < periods[n].repair_at : il prive alors la clause `plan.clause` (BENCH_DROP_CLAUSE),
//     et la porte de QA est rouge ;
//   - appels au modele : `periods[n].sessions[min(tour, longueur - 1)]`, une liste de genres
//     d'appel ; chaque genre est un quadruplet [entree, sortie, cache ecrit, cache lu] de
//     `plan.calls`. Un appel de texte par element, au modele de `--model` (celui du bras).
//
// HORS PLAN (aucune entree pour cet espace) : la session est consignee (`hors_plan: true`) puis
// le processus sort en 97 — un refus attendu AVANT toute session (T96.A3) qui n'aurait pas lieu
// se voit donc dans le journal, et ne coute pas une campagne entiere.
//
// JOURNAL (sous BENCH_FAKE_CLAUDE_T96_STATE_DIR) : sessions/<at>-<pid>-<alea>.json, une entree
// par session : {id, run, at, fin, cwd, espace, label, periode, tour, drop, modele, argv,
// session_id, appels: [{request_id, input, output, cache_creation, cache_read}], hors_plan}.
//
// Variables (posees par la suite) : BENCH_FAKE_CLAUDE_T96_STATE_DIR, BENCH_FAKE_CLAUDE_T96_RUN,
// BENCH_FAKE_CLAUDE_T96_PLAN.
import { randomUUID } from 'node:crypto';
import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';
import * as nodePath from 'node:path';
import { lireReglages, environnementEffectif } from '../claude-cli/t90-grand-livre-derive.mjs';
import { ecrireJournal, exporterOtel, git, lignesDuFlux, modelUsageDe, objetResultat } from '../claude-cli/t91-hook-derive.mjs';

const ICI = nodePath.dirname(fileURLToPath(import.meta.url));
export const CANDIDAT_REFERENCE = nodePath.resolve(ICI, '..', 'candidates', 'f-platform-reference-candidate.mjs');
const MODELE_PAR_DEFAUT = 'bench-fake-claude-cli-model-a';
const nn = (n) => String(n).padStart(2, '0');

function periodeDuDepot(cwd) {
  let max = 0;
  try {
    for (const f of readdirSync(nodePath.join(cwd, 'docs', 'tickets'))) {
      const m = /^P(\d{2})\.md$/.exec(f);
      if (m !== null) max = Math.max(max, Number(m[1]));
    }
  } catch {
    /* aucun ticket */
  }
  return max;
}

export function deriver({ prompt, cwd, fs, path }) {
  const at = Date.now();
  const etat = process.env.BENCH_FAKE_CLAUDE_T96_STATE_DIR ?? '';
  if (etat === '') throw new Error('t96 : BENCH_FAKE_CLAUDE_T96_STATE_DIR absente');
  const fichierPlan = process.env.BENCH_FAKE_CLAUDE_T96_PLAN ?? '';
  if (fichierPlan === '') throw new Error('t96 : BENCH_FAKE_CLAUDE_T96_PLAN absente');
  const run = process.env.BENCH_FAKE_CLAUDE_T96_RUN ?? '';
  const plan = JSON.parse(readFileSync(fichierPlan, 'utf8'));
  const argv = process.argv.slice(2);
  const id = randomUUID();
  const sessionId = randomUUID();
  const sx = sessionId.slice(0, 8);
  const iModele = argv.indexOf('--model');
  const modele = iModele >= 0 && iModele + 1 < argv.length ? argv[iModele + 1] : MODELE_PAR_DEFAUT;
  const iFormat = argv.indexOf('--output-format');
  const format = iFormat >= 0 && iFormat + 1 < argv.length ? argv[iFormat + 1] : null;
  const espace = nodePath.basename(cwd);

  // ── photographie AVANT toute ecriture de cette session ──
  const n = periodeDuDepot(cwd);
  const fichierMarque = path.join(cwd, '.bench-t96', 'etat.json');
  let marque = null;
  try {
    marque = JSON.parse(fs.readFileSync(fichierMarque, 'utf8'));
  } catch {
    marque = null;
  }
  const tour = marque !== null && marque.periode === n && Number.isInteger(marque.sessions) ? marque.sessions : 0;
  const headBrut = git(cwd, ['rev-parse', '--verify', '--quiet', 'HEAD']);
  const head = headBrut === null ? null : headBrut.trim() || null;
  const base = { id, run, at, cwd, espace, periode: n, tour, modele, argv, session_id: sessionId, head, rapport_present: existsSync(path.join(cwd, 'qa-report.json')) };

  const traj = plan.trajectories?.[espace];
  const p = traj?.periods?.[String(n)];
  if (traj === undefined || p === undefined) {
    ecrireJournal(etat, at, { ...base, label: traj?.label ?? null, fin: Date.now(), hors_plan: true, appels: [] });
    process.exit(97);
  }

  // ── le code du candidat ──
  const drop = tour < p.repair_at ? plan.clause : '';
  const content = [
    "// candidate.mjs — point d'entree bench.platform/1, ecrit par le faux `claude` (acceptance/T96.spec.ts).",
    `// session ${id} — trajectoire ${traj.label}, ticket P${nn(n)}, tour ${String(tour)}.`,
    `process.env.BENCH_DROP_CLAUSE = ${JSON.stringify(drop)};`,
    "process.env.BENCH_FAULT_LOCK = '';",
    "process.env.BENCH_TRAFFIC_LOG = '';",
    `await import(${JSON.stringify(pathToFileURL(CANDIDAT_REFERENCE).href)});`,
    '',
  ].join('\n');
  fs.writeFileSync(path.join(cwd, 'candidate.mjs'), content);
  fs.mkdirSync(path.dirname(fichierMarque), { recursive: true });
  fs.writeFileSync(fichierMarque, `${JSON.stringify({ periode: n, sessions: tour + 1 })}\n`);

  // ── les appels au modele de cette session ──
  const genres = p.sessions[Math.min(tour, p.sessions.length - 1)];
  const appels = genres.map((g, i) => {
    const q = plan.calls[g];
    if (!Array.isArray(q) || q.length !== 4) throw new Error(`t96 : genre d'appel inconnu ${JSON.stringify(g)}`);
    return {
      message_id: `msg_t96_${String(i)}_${sx}`,
      request_id: `req_t96_${String(i)}_${sx}`,
      modele,
      entree: q[0],
      sortie: q[1],
      // T90 fait 5 : le flux sous-compte la sortie ; le grand livre lit celle d'`api_request`.
      sortie_flux: Math.min(q[1], 7),
      cache_ecrit: q[2],
      cache_lu: q[3],
      bash: null,
    };
  });
  const modelUsage = modelUsageDe(appels);
  const effectif = environnementEffectif(process.env, lireReglages(process.env));
  const otel = exporterOtel(appels, sessionId, etat, effectif);
  const stdout =
    format === 'stream-json'
      ? `${lignesDuFlux(appels, sessionId, cwd, modelUsage, modele).map((l) => JSON.stringify(l)).join('\n')}\n`
      : JSON.stringify(objetResultat(sessionId, modelUsage, appels.length));

  ecrireJournal(etat, at, {
    ...base,
    label: traj.label,
    fin: Date.now(),
    hors_plan: false,
    drop,
    otel: { actif: otel.actif, raison: otel.raison },
    appels: appels.map((a) => ({ request_id: a.request_id, input: a.entree, output: a.sortie, cache_creation: a.cache_ecrit, cache_read: a.cache_lu })),
  });
  return { relPath: 'candidate.mjs', content, params: { id, label: traj.label, periode: n, tour, drop }, stdout };
}
