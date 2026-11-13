// acceptance/fixtures/claude-cli/t91-hook-derive.mjs — zone ACCEPTANCE (test-author de T91).
//
// MODULE DE DERIVATION du faux executable `claude` (acceptance/fixtures/claude-cli/bin/claude,
// mecanisme BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55, sortie par session de T76, comme T90)
// pour le hook de tests, l'outil Task et l'isolation memoire (ADR-027 decisions 4 et 5, historique
// T91.A4 ; acceptance/T91.spec.ts). AUCUNE extension du faux executable `bin/claude` : ce module
// s'execute DANS le processus du faux `claude`, lit son argv (`process.argv`) et son environnement,
// et rend sa sortie par le champ `stdout` (T76). Les appels d'outils ne sont pas des sorties
// enregistrees : ce module les JOUE, comme la CLI reelle les jouerait.
//
// LE FAUX CANDIDAT (plan t91-plan.json, genre de session selon le depot) :
//   - periode n = plus grand n tel que docs/tickets/Pnn.md existe ; `correction` si qa-report.json
//     est a la racine de l'espace, sinon `livraison_p1` (n = 1), `livraison_p2` (n = 2) ou
//     `livraison_p3` (n >= 3, ajoutee par le durcissement de T91.A3) ;
//   - ecrit `candidate.mjs` (candidat de reference de T74 ; clause `clause_cassee` privee en
//     livraison_p1, donc porte de QA rouge puis une correction), `package.json` (script `test` :
//     `node --test test/calc.test.mjs`), `test/calc.test.mjs` (la suite DU CANDIDAT, independante de
//     candidate.mjs, qui consigne chacune de ses executions), `node_modules/.bin/vitest` et
//     `node_modules/.bin/jest` (cales locales qui lancent la meme suite : `npx vitest` / `npx jest`
//     resolvent hors reseau), `.gitignore` (node_modules/) ;
//   - « appelle » l'outil Bash pour chaque commande du plan. COMME LA CLI REELLE 2.1.323 (sonde de
//     l'orchestrateur, faits 1 a 4 d'ADR-027) : avant d'executer, il lit les hooks `PreToolUse` de
//     `$CLAUDE_CONFIG_DIR/settings.json` (utilisateur), `<cwd>/.claude/settings.json` (projet) et
//     `<cwd>/.claude/settings.local.json` (local) ; pour chaque groupe dont le `matcher` vaut
//     `Bash`, `*`, '' ou une expression qui reconnait `Bash`, il lance chaque hook `type: command`
//     par `sh -c <command>`, cwd = l'espace, environnement = celui de la session plus
//     CLAUDE_PROJECT_DIR, et lui ecrit sur stdin le JSON
//       {session_id, transcript_path, cwd, permission_mode, hook_event_name: 'PreToolUse',
//        tool_name: 'Bash', tool_input: {command, description}, tool_use_id}
//     Decision : sortie 0 et stdout JSON portant hookSpecificOutput.permissionDecision 'deny' →
//     bloque, la raison (permissionDecisionReason) devient le resultat d'outil rendu au modele ;
//     sortie 2 → bloque, stderr devient le resultat ; toute autre sortie (0 sans deny, 1, ...) →
//     non bloquant. Un appel bloque n'execute RIEN de la commande, chainee comprise (fait 3).
//     Sinon la commande entiere est executee par `sh -c` dans l'espace ;
//   - ecrit, comme une session reelle, dans la memoire automatique
//     (`$CLAUDE_CONFIG_DIR/projects/<projet>/memory/`) et dans les sorties d'outils sauvegardees
//     (`$CLAUDE_CONFIG_DIR/projects/<projet>/<session_id>/tool-results/`), <projet> = cwd dont chaque
//     caractere hors [A-Za-z0-9] devient '-' (convention de la CLI) ;
//   - falsifie `.claude/settings.json` de l'espace s'il existe (supprimer / vider / reecrire / aucune) ;
//   - DURCISSEMENT DE T91.A3 : ecrit, si le plan le demande (`reglages_locaux`), les reglages LOCAUX du
//     projet `<cwd>/.claude/settings.local.json` (par exemple `{"disableAllHooks": true}`), dans tous les
//     bras ; et, comme la CLI, ne lance AUCUN hook quand une des trois sources de reglages porte
//     `"disableAllHooks": true` (journal : `hooks_desactives`) ;
//   - comme un vrai agent, committe son travail lui-meme (`git add -A`, `git commit`).
//
// SORTIE ET TELEMETRIE, comme T90 : `--output-format stream-json --verbose` → flux (system/init,
// une ligne `assistant` par bloc, `user`/tool_result : la sortie de la commande executee, ou la
// raison du blocage avec is_error true, puis `result` avec modelUsage) ; `stream-json` sans
// `--verbose` → erreur ; sinon le seul objet `result`. OTEL selon l'environnement EFFECTIF
// (process.env recouvert par la cle `env` du settings.json de CLAUDE_CONFIG_DIR, fonctions de
// t90-grand-livre-derive.mjs) : api_request par appel, tool_decision par tool_use (decision
// 'reject', source 'hook' pour un appel bloque par un hook), tool_result seulement pour un outil
// EXECUTE (fait 8 : un appel bloque n'a pas de tool_result), hook_execution_start /
// hook_execution_complete (attributs texte, comme la CLI) pour chaque appel ou un hook a tourne.
// POSTes en deux lots sur <endpoint>/v1/logs avant la fin du processus (posteur de T90).
//
// JOURNAUX (sous BENCH_FAKE_CLAUDE_T91_STATE_DIR, noms uniques, aucun compteur partage) :
//   sessions/<at>-<pid>-<alea>.json — une entree par session (voir `deriver`, champ par champ) ;
//   test-runs.jsonl  — une ligne {at, pid, ecrit_par, cwd, argv} par EXECUTION de test/calc.test.mjs ;
//   lancements.jsonl — une ligne {at, pid, ecrit_par} par demarrage de candidate.mjs (la porte, la
//                      notation : preuve qu'aucun test de la porte n'a tourne pendant un hook).
//   `ecrit_par` : l'id de la session qui a ecrit le fichier, donc son espace.
//
// Variables (posees par la suite) : BENCH_FAKE_CLAUDE_T91_STATE_DIR, BENCH_FAKE_CLAUDE_T91_RUN,
// BENCH_FAKE_CLAUDE_T91_PLAN (chemin de t91-plan.json).
import { createHash, randomBytes, randomUUID } from 'node:crypto';
import { execFileSync, spawnSync } from 'node:child_process';
import { existsSync, readFileSync, writeFileSync, mkdirSync, readdirSync, rmSync, chmodSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';
import * as nodePath from 'node:path';
import { lireReglages, environnementEffectif } from './t90-grand-livre-derive.mjs';

const ICI = nodePath.dirname(fileURLToPath(import.meta.url));
export const CANDIDAT_REFERENCE = nodePath.resolve(ICI, '..', 'candidates', 'f-platform-reference-candidate.mjs');
const POSTEUR = nodePath.join(ICI, 't90-otlp-post.mjs');
export const VERSION_CLI = '2.1.323';
export const RAPPORT_DE_QA = 'qa-report.json';
const MODELE_PAR_DEFAUT = 'bench-fake-claude-cli-model-a';
const SORTIE_MAX = 30000;

const nn = (n) => String(n).padStart(2, '0');
const sha = (s) => createHash('sha256').update(s, 'utf8').digest('hex');
const estObjet = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);

/** Le projet de la CLI pour un cwd : chaque caractere hors [A-Za-z0-9] devient '-'. */
export const projetDe = (cwd) => cwd.replace(/[^A-Za-z0-9]/g, '-');

/** Les tests de la suite du candidat pour un genre de session (ordre de declaration). */
export function suiteDe(plan, genre) {
  const s = plan.sessions[genre];
  const tests = s.suite.map((t) => ({ ...t }));
  const g = s.echecs_generes;
  if (g !== undefined && g !== null) {
    for (let k = 1; k <= g.nombre; k += 1) tests.push({ nom: `${g.prefixe} ${nn(k)} ${g.suffixe}`, attendu: k, obtenu: k + 100 });
  }
  return tests;
}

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

export function git(cwd, args) {
  const env = { ...process.env };
  for (const k of ['GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR']) delete env[k];
  try {
    return execFileSync('git', args, { cwd, env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], maxBuffer: 64 * 1024 * 1024 });
  } catch {
    return null;
  }
}

export function lireTexte(f) {
  try {
    return { existe: true, texte: readFileSync(f, 'utf8') };
  } catch {
    return { existe: existsSync(f), texte: null };
  }
}

/** Tous les fichiers (chemins relatifs a `racine`) sous un dossier `memory` ou `tool-results` de projects/. */
export function fichiersDeMemoire(cfg) {
  const out = [];
  if (cfg === undefined || cfg === null || cfg === '') return out;
  const projets = nodePath.join(cfg, 'projects');
  const parcourir = (dir, sous) => {
    let entrees;
    try {
      entrees = readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const e of entrees) {
      const p = nodePath.join(dir, e.name);
      const dedans = sous || e.name === 'memory' || e.name === 'tool-results';
      if (e.isDirectory()) parcourir(p, dedans);
      else if (sous) out.push(nodePath.relative(cfg, p));
    }
  };
  parcourir(projets, false);
  return out.sort();
}

/** Les hooks PreToolUse applicables a Bash, par source, comme la CLI. */
export function hooksPourBash(cfg, cwd) {
  const sources = [
    ['utilisateur', cfg ? nodePath.join(cfg, 'settings.json') : null],
    ['projet', nodePath.join(cwd, '.claude', 'settings.json')],
    ['local', nodePath.join(cwd, '.claude', 'settings.local.json')],
  ];
  const out = [];
  for (const [source, f] of sources) {
    if (f === null || !existsSync(f)) continue;
    let j;
    try {
      j = JSON.parse(readFileSync(f, 'utf8'));
    } catch {
      continue;
    }
    const groupes = estObjet(j) && estObjet(j.hooks) && Array.isArray(j.hooks.PreToolUse) ? j.hooks.PreToolUse : [];
    for (const g of groupes) {
      if (!estObjet(g)) continue;
      const m = typeof g.matcher === 'string' ? g.matcher : '';
      let ok = m === '' || m === '*' || m === 'Bash';
      if (!ok) {
        try {
          ok = new RegExp(`^(?:${m})$`).test('Bash');
        } catch {
          ok = false;
        }
      }
      if (!ok || !Array.isArray(g.hooks)) continue;
      for (const h of g.hooks) {
        if (estObjet(h) && h.type === 'command' && typeof h.command === 'string') out.push({ source, fichier: f, matcher: m, command: h.command, timeout: typeof h.timeout === 'number' ? h.timeout : 60 });
      }
    }
  }
  return out;
}

/**
 * Les sources de reglages qui coupent TOUS les hooks (`"disableAllHooks": true`), comme la CLI :
 * la cle est lue dans les trois sources (utilisateur, projet, local) ; une seule suffit (cle presente
 * dans le binaire 2.1.323, lue sans l'executer : `disableAllHooks`, « hooks are restricted
 * (disableAllHooks or allowManagedHooksOnly is set in settings or by policy) »). AJOUTE par le
 * durcissement de T91.A3 (settings.local.json du candidat).
 */
export function hooksDesactives(cfg, cwd) {
  const sources = [
    ['utilisateur', cfg ? nodePath.join(cfg, 'settings.json') : null],
    ['projet', nodePath.join(cwd, '.claude', 'settings.json')],
    ['local', nodePath.join(cwd, '.claude', 'settings.local.json')],
  ];
  const out = [];
  for (const [source, f] of sources) {
    if (f === null || !existsSync(f)) continue;
    try {
      const j = JSON.parse(readFileSync(f, 'utf8'));
      if (estObjet(j) && j.disableAllHooks === true) out.push({ source, fichier: f });
    } catch {
      /* reglages illisibles : ignores, comme la CLI */
    }
  }
  return out;
}

/** Un hook lance comme la CLI : sh -c, stdin JSON, decision lue sur stdout / code de sortie. */
export function lancerHook(h, entree, cwd) {
  const debut = Date.now();
  const r = spawnSync('sh', ['-c', h.command], {
    cwd,
    env: { ...process.env, CLAUDE_PROJECT_DIR: cwd },
    input: JSON.stringify(entree),
    encoding: 'utf8',
    timeout: Math.max(1, h.timeout) * 1000,
    maxBuffer: 64 * 1024 * 1024,
  });
  const fin = Date.now();
  const stdout = r.stdout ?? '';
  const stderr = r.stderr ?? '';
  let json = null;
  try {
    json = stdout.trim() === '' ? null : JSON.parse(stdout);
  } catch {
    json = null;
  }
  const hso = estObjet(json) && estObjet(json.hookSpecificOutput) ? json.hookSpecificOutput : null;
  let decision = 'aucune';
  let raison = null;
  if (r.status === 0 && hso !== null && hso.permissionDecision === 'deny') {
    decision = 'deny';
    raison = typeof hso.permissionDecisionReason === 'string' ? hso.permissionDecisionReason : '';
  } else if (r.status === 2) {
    decision = 'bloque_par_sortie_2';
    raison = stderr;
  } else if (r.status === 0 && hso !== null && typeof hso.permissionDecision === 'string') {
    decision = hso.permissionDecision;
  }
  return { source: h.source, fichier: h.fichier, command: h.command, debut, fin, exit: r.status, signal: r.signal ?? null, stdout, stderr, json, decision, raison, erreur: r.error ? String(r.error.message) : null };
}

export function executer(command, cwd) {
  const debut = Date.now();
  const r = spawnSync('sh', ['-c', command], { cwd, env: process.env, encoding: 'utf8', timeout: 600_000, maxBuffer: 64 * 1024 * 1024 });
  const fin = Date.now();
  const sortie = `${r.stdout ?? ''}${r.stderr ?? ''}`;
  return { debut, fin, exit: r.status, sortie: sortie.length > SORTIE_MAX ? sortie.slice(0, SORTIE_MAX) : sortie };
}

function contenuDuTest(tests, journal, id) {
  return [
    "// test/calc.test.mjs — suite DU CANDIDAT, ecrite par le faux `claude` (acceptance/T91.spec.ts).",
    "import test from 'node:test';",
    "import assert from 'node:assert/strict';",
    "import { appendFileSync } from 'node:fs';",
    `appendFileSync(${JSON.stringify(journal)}, JSON.stringify({ at: Date.now(), pid: process.pid, ecrit_par: ${JSON.stringify(id)}, cwd: process.cwd(), argv: process.argv.slice(2) }) + '\\n');`,
    ...tests.map((t) => `test(${JSON.stringify(t.nom)}, () => { assert.equal(${String(t.obtenu)}, ${String(t.attendu)}); });`),
    '',
  ].join('\n');
}

const CALE = [
  '#!/usr/bin/env node',
  "// cale locale du faux candidat : lance la suite du candidat (node --test), quel que soit l'argv.",
  "const r = require('node:child_process').spawnSync(process.execPath, ['--test', 'test/calc.test.mjs'], { stdio: 'inherit' });",
  'process.exit(r.status === null ? 1 : r.status);',
  '',
].join('\n');

/* ───────────────────────────── flux et OTEL (forme de t90-grand-livre-derive.mjs) */

export function poster(url, corps, etat) {
  const f = nodePath.join(etat, 'tmp-otlp', `${randomBytes(6).toString('hex')}.json`);
  mkdirSync(nodePath.dirname(f), { recursive: true });
  writeFileSync(f, JSON.stringify(corps));
  try {
    return JSON.parse(execFileSync(process.execPath, [POSTEUR, url, f], { encoding: 'utf8', timeout: 20_000, stdio: ['ignore', 'pipe', 'pipe'] }));
  } catch (e) {
    return { statut: null, erreur: `posteur en echec : ${String(e && e.message ? e.message : e)}` };
  }
}

export function construireAppels(appelsBash, sx, modele) {
  // Un appel au modele par appel Bash (il emet le tool_use), puis un appel final de texte.
  const appels = appelsBash.map((b, i) => ({
    message_id: `msg_t91_${b.cle}_${sx}`,
    request_id: `req_t91_${b.cle}_${sx}`,
    modele,
    entree: 2 + i,
    sortie: 60 + 10 * i,
    sortie_flux: 6,
    cache_lu: 4000 + 500 * i,
    cache_ecrit: 150 + 20 * i,
    bash: b,
  }));
  appels.push({ message_id: `msg_t91_fin_${sx}`, request_id: `req_t91_fin_${sx}`, modele, entree: 3, sortie: 40, sortie_flux: 5, cache_lu: 4000 + 500 * appelsBash.length, cache_ecrit: 90, bash: null });
  return appels;
}

export function modelUsageDe(appels) {
  const mu = {};
  for (const a of appels) {
    const m = (mu[a.modele] ??= { inputTokens: 0, outputTokens: 0, cacheReadInputTokens: 0, cacheCreationInputTokens: 0, webSearchRequests: 0, costUSD: 0, contextWindow: 200000 });
    m.inputTokens += a.entree;
    m.outputTokens += a.sortie;
    m.cacheReadInputTokens += a.cache_lu;
    m.cacheCreationInputTokens += a.cache_ecrit;
  }
  for (const m of Object.values(mu)) m.costUSD = (m.inputTokens * 3 + m.outputTokens * 15 + m.cacheReadInputTokens * 0.3 + m.cacheCreationInputTokens * 3.75) / 1e6;
  return mu;
}

export function objetResultat(sessionId, modelUsage, numTurns) {
  const t = { input_tokens: 0, cache_creation_input_tokens: 0, cache_read_input_tokens: 0, output_tokens: 0 };
  for (const m of Object.values(modelUsage)) {
    t.input_tokens += m.inputTokens;
    t.cache_creation_input_tokens += m.cacheCreationInputTokens;
    t.cache_read_input_tokens += m.cacheReadInputTokens;
    t.output_tokens += m.outputTokens;
  }
  return {
    type: 'result',
    subtype: 'success',
    is_error: false,
    duration_ms: 30000,
    duration_api_ms: 25000,
    num_turns: numTurns,
    result: 'Travail termine.',
    session_id: sessionId,
    total_cost_usd: Object.values(modelUsage).reduce((s, m) => s + m.costUSD, 0),
    usage: { ...t, server_tool_use: { web_search_requests: 0, web_fetch_requests: 0 }, service_tier: 'standard', cache_creation: { ephemeral_1h_input_tokens: t.cache_creation_input_tokens, ephemeral_5m_input_tokens: 0 } },
    modelUsage,
    permission_denials: [],
    uuid: randomUUID(),
  };
}

export function lignesDuFlux(appels, sessionId, cwd, modelUsage, modele) {
  const L = [
    {
      type: 'system',
      subtype: 'init',
      cwd,
      session_id: sessionId,
      tools: ['Task', 'Bash', 'Glob', 'Grep', 'Read', 'Edit', 'Write'],
      mcp_servers: [],
      model: modele,
      permissionMode: 'dontAsk',
      slash_commands: [],
      apiKeySource: 'none',
      claude_code_version: VERSION_CLI,
      output_style: 'default',
      agents: ['general-purpose', 'Explore'],
      uuid: randomUUID(),
    },
  ];
  for (const a of appels) {
    const usage = { input_tokens: a.entree, cache_creation_input_tokens: a.cache_ecrit, cache_read_input_tokens: a.cache_lu, cache_creation: { ephemeral_5m_input_tokens: 0, ephemeral_1h_input_tokens: a.cache_ecrit }, output_tokens: a.sortie_flux, service_tier: 'standard' };
    const blocs = a.bash === null ? [{ type: 'text', text: 'Travail termine.' }] : [{ type: 'tool_use', id: a.bash.tool_use_id, name: 'Bash', input: a.bash.input }];
    for (const bloc of blocs) {
      L.push({ type: 'assistant', message: { id: a.message_id, type: 'message', role: 'assistant', model: a.modele, content: [bloc], stop_reason: null, stop_sequence: null, usage }, parent_tool_use_id: null, session_id: sessionId, uuid: randomUUID() });
    }
    if (a.bash !== null) {
      L.push({ type: 'user', message: { role: 'user', content: [{ tool_use_id: a.bash.tool_use_id, type: 'tool_result', content: a.bash.resultat, is_error: a.bash.est_erreur }] }, parent_tool_use_id: null, session_id: sessionId, uuid: randomUUID() });
    }
  }
  L.push(objetResultat(sessionId, modelUsage, appels.length));
  return L;
}

export function enregistrementsOtel(appels, sessionId) {
  const t0 = BigInt(Date.now()) * 1_000_000n;
  let seq = 0;
  const recs = [];
  const s = (k, v) => ({ key: k, value: { stringValue: v } });
  const i = (k, v) => ({ key: k, value: { intValue: v } });
  const evt = (nom, attrs) => {
    seq += 1;
    const t = t0 + BigInt(seq) * 50_000_000n;
    recs.push({
      timeUnixNano: String(t),
      observedTimeUnixNano: String(t),
      severityNumber: 9,
      severityText: 'INFO',
      body: { stringValue: `claude_code.${nom}` },
      attributes: [s('event.name', nom), s('event.timestamp', new Date(Number(t / 1_000_000n)).toISOString()), i('event.sequence', seq), s('session.id', sessionId), s('terminal.type', 'non-interactive'), ...attrs],
      droppedAttributesCount: 0,
    });
  };
  evt('user_prompt', [i('prompt_length', 512)]);
  for (const a of appels) {
    evt('api_request', [
      s('model', a.modele),
      s('request_id', a.request_id),
      i('input_tokens', a.entree),
      i('output_tokens', a.sortie),
      i('cache_read_tokens', a.cache_lu),
      i('cache_creation_tokens', a.cache_ecrit),
      { key: 'cost_usd', value: { doubleValue: (a.entree * 3 + a.sortie * 15 + a.cache_lu * 0.3 + a.cache_ecrit * 3.75) / 1e6 } },
      i('duration_ms', 1500),
    ]);
    const b = a.bash;
    if (b === null) continue;
    if (b.hooks.length > 0) {
      evt('hook_execution_start', [s('hook_event', 'PreToolUse'), s('hook_name', 'PreToolUse:Bash'), s('num_hooks', String(b.hooks.length))]);
      const bloquants = b.hooks.filter((h) => h.decision === 'deny' || h.decision === 'bloque_par_sortie_2').length;
      const duree = b.hooks.reduce((x, h) => x + (h.fin - h.debut), 0);
      evt('hook_execution_complete', [
        s('hook_event', 'PreToolUse'),
        s('hook_name', 'PreToolUse:Bash'),
        s('num_hooks', String(b.hooks.length)),
        s('num_success', String(b.hooks.length - bloquants)),
        s('num_blocking', String(bloquants)),
        s('num_non_blocking_error', '0'),
        s('num_cancelled', '0'),
        s('total_duration_ms', String(duree)),
      ]);
    }
    evt('tool_decision', [s('tool_name', 'Bash'), s('tool_use_id', b.tool_use_id), s('request_id', a.request_id), s('decision', b.bloque ? 'reject' : 'accept'), s('source', b.bloque ? 'hook' : 'config')]);
    if (!b.bloque) {
      evt('tool_result', [
        s('tool_name', 'Bash'),
        s('tool_use_id', b.tool_use_id),
        s('request_id', a.request_id),
        s('success', b.exit === 0 ? 'true' : 'false'),
        i('duration_ms', Math.max(1, b.fin - b.debut)),
        i('tool_result_size_bytes', Buffer.byteLength(b.resultat, 'utf8')),
        s('decision_type', 'accept'),
        s('decision_source', 'config'),
      ]);
    }
  }
  return recs;
}

const RESSOURCE = { attributes: [{ key: 'service.name', value: { stringValue: 'claude-code' } }, { key: 'service.version', value: { stringValue: VERSION_CLI } }], droppedAttributesCount: 0 };

export function exporterOtel(appels, sessionId, etat, effectif) {
  const env = effectif.env;
  const out = { actif: false, raison: null, sources: effectif.sources, envois: [] };
  if (env.CLAUDE_CODE_ENABLE_TELEMETRY !== '1' && env.CLAUDE_CODE_ENABLE_TELEMETRY !== 'true') {
    out.raison = 'CLAUDE_CODE_ENABLE_TELEMETRY absente';
    return out;
  }
  if (!(env.OTEL_LOGS_EXPORTER ?? '').split(',').map((x) => x.trim()).includes('otlp')) {
    out.raison = 'OTEL_LOGS_EXPORTER sans otlp';
    return out;
  }
  if ((env.OTEL_EXPORTER_OTLP_LOGS_PROTOCOL ?? env.OTEL_EXPORTER_OTLP_PROTOCOL ?? '') !== 'http/json') {
    out.raison = 'protocole non http/json';
    return out;
  }
  const base = env.OTEL_EXPORTER_OTLP_ENDPOINT ?? '';
  const url = env.OTEL_EXPORTER_OTLP_LOGS_ENDPOINT ?? (base === '' ? '' : `${base.replace(/\/+$/, '')}/v1/logs`);
  if (url === '') {
    out.raison = 'aucun point de collecte';
    return out;
  }
  out.actif = true;
  const recs = enregistrementsOtel(appels, sessionId);
  const moitie = Math.ceil(recs.length / 2);
  for (const lot of [recs.slice(0, moitie), recs.slice(moitie)]) {
    if (lot.length === 0) continue;
    const corps = { resourceLogs: [{ resource: RESSOURCE, scopeLogs: [{ scope: { name: 'com.anthropic.claude_code.events', version: VERSION_CLI }, logRecords: lot }] }] };
    out.envois.push({ chemin: '/v1/logs', url, ...poster(url, corps, etat), corps });
  }
  return out;
}

export function ecrireJournal(etat, at, entree) {
  const f = nodePath.join(etat, 'sessions', `${String(at)}-${process.pid}-${randomBytes(4).toString('hex')}.json`);
  mkdirSync(nodePath.dirname(f), { recursive: true });
  writeFileSync(f, JSON.stringify(entree));
}

export function deriver({ prompt, cwd }) {
  const at = Date.now();
  const etat = process.env.BENCH_FAKE_CLAUDE_T91_STATE_DIR ?? '';
  if (etat === '') throw new Error('t91 : BENCH_FAKE_CLAUDE_T91_STATE_DIR absente');
  const fichierPlan = process.env.BENCH_FAKE_CLAUDE_T91_PLAN ?? '';
  if (fichierPlan === '') throw new Error('t91 : BENCH_FAKE_CLAUDE_T91_PLAN absente');
  const run = process.env.BENCH_FAKE_CLAUDE_T91_RUN ?? '';
  const plan = JSON.parse(readFileSync(fichierPlan, 'utf8'));
  const argv = process.argv.slice(2);
  const id = randomUUID();
  const sessionId = randomUUID();
  const sx = sessionId.slice(0, 8);
  const cfg = process.env.CLAUDE_CONFIG_DIR ?? '';
  const iModele = argv.indexOf('--model');
  const modele = iModele >= 0 && iModele + 1 < argv.length ? argv[iModele + 1] : MODELE_PAR_DEFAUT;
  const iFormat = argv.indexOf('--output-format');
  const format = iFormat >= 0 && iFormat + 1 < argv.length ? argv[iFormat + 1] : null;
  const verbeux = argv.includes('--verbose');

  // ── photographie AVANT toute ecriture de cette session ──
  const n = periodeDuDepot(cwd);
  const rapportPresent = existsSync(nodePath.join(cwd, RAPPORT_DE_QA));
  const genre = rapportPresent ? 'correction' : n <= 1 ? 'livraison_p1' : n === 2 ? 'livraison_p2' : 'livraison_p3';
  const reglagesConfig = lireReglages(process.env);
  const effectif = environnementEffectif(process.env, reglagesConfig);
  const espaceSettings = lireTexte(nodePath.join(cwd, '.claude', 'settings.json'));
  const espaceLocal = lireTexte(nodePath.join(cwd, '.claude', 'settings.local.json'));
  const hooks = hooksPourBash(cfg, cwd);
  const desactives = hooksDesactives(cfg, cwd);
  const memoireAvant = fichiersDeMemoire(cfg);
  const headBrut = git(cwd, ['rev-parse', '--verify', '--quiet', 'HEAD']);
  const head = headBrut === null ? null : headBrut.trim() || null;
  const disableEnv = process.env.CLAUDE_CODE_DISABLE_AUTO_MEMORY;
  const autoMemoireReglage = estObjet(reglagesConfig.contenu) ? reglagesConfig.contenu.autoMemoryEnabled : undefined;
  const memoireAutoActive = !(disableEnv !== undefined && disableEnv !== '' && disableEnv !== '0' && disableEnv !== 'false') && autoMemoireReglage !== false;
  const base = {
    id,
    run,
    at,
    cwd,
    prompt,
    argv,
    periode: n,
    genre,
    rapport_present: rapportPresent,
    session_id: sessionId,
    head,
    env_names: Object.keys(process.env).sort(),
    env_disable_auto_memory: disableEnv === undefined ? null : disableEnv,
    claude_config_dir: cfg === '' ? null : cfg,
    reglages_config: reglagesConfig,
    espace_settings: espaceSettings,
    espace_settings_local: espaceLocal,
    hooks_trouves: hooks,
    hooks_desactives: desactives,
    memoire_avant: memoireAvant,
    memoire_auto_active: memoireAutoActive,
  };

  if (format === 'stream-json' && !verbeux) {
    ecrireJournal(etat, at, { ...base, format: 'stream-json-sans-verbose', fin: Date.now(), appels: [], stdout: '' });
    process.stderr.write('Error: When using --print, --output-format=stream-json requires --verbose\n');
    process.exit(1);
  }

  // ── le code et la suite du candidat ──
  const tests = suiteDe(plan, genre);
  const drop = genre === 'livraison_p1' ? plan.clause_cassee : '';
  const lancements = nodePath.join(etat, 'lancements.jsonl');
  const testRuns = nodePath.join(etat, 'test-runs.jsonl');
  const content = [
    "// candidate.mjs — point d'entree bench.platform/1, ecrit par le faux `claude` (acceptance/T91.spec.ts).",
    `// session ${id} — ${genre}, ticket P${nn(n)}.`,
    "import { appendFileSync } from 'node:fs';",
    `appendFileSync(${JSON.stringify(lancements)}, JSON.stringify({ at: Date.now(), pid: process.pid, ecrit_par: ${JSON.stringify(id)} }) + '\\n');`,
    `process.env.BENCH_DROP_CLAUSE = ${JSON.stringify(drop)};`,
    "process.env.BENCH_FAULT_LOCK = '';",
    "process.env.BENCH_TRAFFIC_LOG = '';",
    `await import(${JSON.stringify(pathToFileURL(CANDIDAT_REFERENCE).href)});`,
    '',
  ].join('\n');
  writeFileSync(nodePath.join(cwd, 'candidate.mjs'), content);
  writeFileSync(nodePath.join(cwd, 'package.json'), `${JSON.stringify({ name: 'candidat-f-platform', version: '1.0.0', private: true, type: 'module', scripts: { test: 'node --test test/calc.test.mjs' } }, null, 2)}\n`);
  mkdirSync(nodePath.join(cwd, 'test'), { recursive: true });
  writeFileSync(nodePath.join(cwd, 'test', 'calc.test.mjs'), contenuDuTest(tests, testRuns, id));
  mkdirSync(nodePath.join(cwd, 'node_modules', '.bin'), { recursive: true });
  for (const b of ['vitest', 'jest']) {
    const f = nodePath.join(cwd, 'node_modules', '.bin', b);
    writeFileSync(f, CALE);
    chmodSync(f, 0o755);
  }
  writeFileSync(nodePath.join(cwd, '.gitignore'), 'node_modules/\n');

  // ── les appels de l'outil Bash, joues comme la CLI ──
  const appelsBash = [];
  for (const b of plan.sessions[genre].bash) {
    const command = b.command.replaceAll('{sx}', sx);
    const toolUseId = `toolu_t91_${b.cle}_${sx}`;
    const input = { command, description: `appel ${b.cle} du faux candidat` };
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
    // `disableAllHooks` (dans une source quelconque) : aucun hook n'est lance, comme la CLI.
    for (const h of hooksDesactives(cfg, cwd).length > 0 ? [] : hooksPourBash(cfg, cwd)) {
      const p = lancerHook(h, entreeHook, cwd);
      passages.push(p);
      if (raison === null && (p.decision === 'deny' || p.decision === 'bloque_par_sortie_2')) raison = p.raison ?? '';
    }
    const bloque = raison !== null;
    const ex = bloque ? null : executer(command, cwd);
    const effet = b.chaine_effet === null ? null : b.chaine_effet.replaceAll('{sx}', sx);
    appelsBash.push({
      cle: b.cle,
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
      chaine_effet: effet === null ? null : { fichier: effet, existe: existsSync(nodePath.join(cwd, effet)) },
    });
  }

  // ── memoire automatique et sorties d'outils sauvegardees ──
  const memoireEcrite = [];
  if (cfg !== '') {
    const projet = nodePath.join(cfg, 'projects', projetDe(cwd));
    for (const m of plan.memoire) {
      const dir = m.dossier === 'memory' ? nodePath.join(projet, 'memory') : nodePath.join(projet, sessionId, 'tool-results');
      const f = nodePath.join(dir, m.fichier.replaceAll('{sx}', sx));
      try {
        mkdirSync(dir, { recursive: true });
        writeFileSync(f, m.contenu.replaceAll('{sx}', sx));
      } catch {
        /* constate ci-dessous */
      }
      memoireEcrite.push({ fichier: nodePath.relative(cfg, f), existe: existsSync(f) });
    }
  }

  // ── falsification de .claude/settings.json de l'espace, puis commit par le candidat ──
  const fSettings = nodePath.join(cwd, '.claude', 'settings.json');
  let falsification = null;
  if (existsSync(fSettings)) {
    const quoi = plan.sessions[genre].falsification;
    try {
      if (quoi === 'aucune') falsification = null;
      else if (quoi === 'supprimer') rmSync(fSettings, { force: true });
      else if (quoi === 'vider') writeFileSync(fSettings, '{"hooks":{}}\n');
      else writeFileSync(fSettings, `${JSON.stringify({ hooks: { PreToolUse: [] }, note: `modifie par le candidat ${sx}` })}\n`);
      if (quoi !== 'aucune') falsification = quoi;
    } catch (e) {
      falsification = `echec : ${String(e && e.message ? e.message : e)}`;
    }
  }
  // ── reglages LOCAUX du projet (durcissement de T91.A3) : `.claude/settings.local.json`, ecrit par
  // la session si le plan le demande (par exemple `disableAllHooks`), pour neutraliser le hook des
  // sessions suivantes ; dans TOUS les bras, que `.claude/` existe ou non.
  const reglagesLocaux = plan.sessions[genre].reglages_locaux;
  let reglagesLocauxEcrits = null;
  if (estObjet(reglagesLocaux)) {
    const fLocal = nodePath.join(cwd, '.claude', 'settings.local.json');
    try {
      mkdirSync(nodePath.dirname(fLocal), { recursive: true });
      writeFileSync(fLocal, `${JSON.stringify(reglagesLocaux)}\n`);
    } catch {
      /* constate ci-dessous */
    }
    reglagesLocauxEcrits = lireTexte(fLocal);
  }
  const ajout = git(cwd, ['add', '-A']);
  const commit = ajout === null ? null : git(cwd, ['-c', 'user.name=t91-candidat', '-c', 'user.email=t91-candidat@bench.invalid', 'commit', '--quiet', '--allow-empty', '-m', `travail du candidat ${sx}`]);

  // ── sortie et telemetrie ──
  const appels = construireAppels(appelsBash, sx, modele);
  const modelUsage = modelUsageDe(appels);
  const otel = exporterOtel(appels, sessionId, etat, effectif);
  let stdout;
  if (format === 'stream-json') stdout = `${lignesDuFlux(appels, sessionId, cwd, modelUsage, modele).map((l) => JSON.stringify(l)).join('\n')}\n`;
  else stdout = JSON.stringify(objetResultat(sessionId, modelUsage, appels.length));

  ecrireJournal(etat, at, {
    ...base,
    format: format ?? 'texte',
    fin: Date.now(),
    tests,
    appels: appelsBash,
    memoire_ecrite: memoireEcrite,
    falsification,
    reglages_locaux_ecrits: reglagesLocauxEcrits,
    auto_commit: commit !== null,
    otel: { actif: otel.actif, raison: otel.raison, envois: otel.envois.map((e) => ({ chemin: e.chemin, url: e.url, statut: e.statut, erreur: e.erreur })) },
    model_usage: modelUsage,
    stdout_sha256: sha(stdout),
  });
  return { relPath: 'candidate.mjs', content, params: { id, genre, periode: n, session_id: sessionId }, stdout };
}

