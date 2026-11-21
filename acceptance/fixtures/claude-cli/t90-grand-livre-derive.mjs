// acceptance/fixtures/claude-cli/t90-grand-livre-derive.mjs — zone ACCEPTANCE (test-author de T90).
//
// MODULE DE DERIVATION du faux executable `claude` (acceptance/fixtures/claude-cli/bin/claude,
// mecanisme BENCH_FAKE_CLAUDE_WORKSPACE_DERIVE_MODULE de T55, sortie par session de T76) pour le
// grand livre des jetons (ADR-027 decision 3, acceptance/T90.spec.ts). Aucune extension du faux
// executable : ce module s'execute DANS le processus du faux `claude`, lit son argv
// (`process.argv`) et son environnement (`process.env`).
//
// UNE SESSION FABRIQUEE, REJOUEE FIDELEMENT A LA SONDE DU 13/11/2026 (`claude` 2.1.323, faits 5,
// 6 et 8 de l'ADR-027). Le PLAN de la session (BENCH_FAKE_CLAUDE_T90_PLAN, fichier JSON) est une
// suite chronologique d'etapes :
//   {appel: {cle, agent, modele, message_id, request_id, entree, sortie, sortie_flux, cache_lu,
//            cache_ecrit, blocs: [{type: thinking|text|tool_use, ...}]}}
//   {resultat: {tool_use_id, octets, is_error, duree_ms}}
// et `agents` : {<agent>: {agent_id, parent_tool_use_id, prompt}} pour les sous-agents.
// Chaque identifiant (message_id, request_id, id de tool_use, agent_id) recoit le suffixe
// `_<8 premiers caracteres de l'id de session>` : deux sessions n'ont aucun identifiant commun.
//
// SORTIE selon l'argv RECU, comme la vraie CLI :
//   - `--output-format stream-json` SANS `--verbose` : message d'erreur de la CLI sur stderr,
//     sortie 1 ;
//   - `--output-format stream-json --verbose` : une ligne JSON par evenement :
//       {type:'system', subtype:'init', session_id, model, tools, ...}
//       {type:'user', message:{content:[{type:'text'}]}, parent_tool_use_id} — prompt de sous-agent
//       {type:'assistant', message:{id, model, content:[UN bloc], usage}, parent_tool_use_id} —
//         UNE LIGNE PAR BLOC : un appel a plusieurs blocs repete son `message.id`, avec le MEME
//         usage sur chaque ligne ; `usage.output_tokens` y vaut `sortie_flux` (SOUS-COMPTE, fait
//         5), les trois autres comptes ceux de l'appel ;
//       {type:'user', message:{content:[{type:'tool_result', tool_use_id, content, is_error}]},
//        parent_tool_use_id}
//       {type:'result', subtype:'success', usage, modelUsage, total_cost_usd, ...} — derniere ligne ;
//   - sinon (`--output-format json`, le lancement d'avant T90) : le seul objet `result`.
//   `modelUsage` : par modele, la somme EXACTE des comptes des appels (`sortie`, pas
//   `sortie_flux`) — sauf panne `somme_differente_de_model_usage`.
//
// TELEMETRIE, comme la vraie CLI (sonde de l'orchestrateur sur `claude` 2.1.323 : la telemetrie
// posee dans la seule cle `env` de `$CLAUDE_CONFIG_DIR/settings.json`, sans aucune variable
// CLAUDE_CODE_* ni OTEL_* dans l'environnement du processus, est bien exportee) : l'environnement
// EFFECTIF est process.env, recouvert par les entrees de la cle `env` du settings.json de
// CLAUDE_CONFIG_DIR (lu au lancement ; aucun repli sur ~/.claude : le faux ne lit jamais la
// configuration de l'utilisateur). La telemetrie n'est exportee que si, DANS CET ENVIRONNEMENT
// EFFECTIF, CLAUDE_CODE_ENABLE_TELEMETRY vaut 1,
// OTEL_LOGS_EXPORTER contient `otlp`, OTEL_EXPORTER_OTLP_PROTOCOL (ou _LOGS_PROTOCOL) vaut
// `http/json` et OTEL_EXPORTER_OTLP_ENDPOINT (ou _LOGS_ENDPOINT) est pose. Les enregistrements
// (OTLP JSON : resourceLogs[].scopeLogs[].logRecords[], `body.stringValue` = `claude_code.<evt>`,
// attributs {key, value:{stringValue|intValue}}) sont POSTes sur `<endpoint>/v1/logs` en DEUX
// lots, AVANT la fin du processus (export vide a la sortie) :
//   claude_code.user_prompt  — au debut ;
//   claude_code.api_request  — par appel : request_id, model, input_tokens, output_tokens (=
//                              `sortie`, exacte), cache_read_tokens, cache_creation_tokens,
//                              cost_usd, duration_ms, et agent_id pour un sous-agent ;
//   claude_code.tool_decision — par tool_use, juste apres son appel : tool_name, tool_use_id,
//                              request_id de l'appel emetteur, decision, source ;
//   claude_code.tool_result  — par resultat : tool_name, tool_use_id, request_id de l'appel
//                              emetteur, success ('true'|'false'), duration_ms,
//                              tool_result_size_bytes (octets UTF-8 du contenu rendu).
//   Les entiers sont des `intValue` nombres ; avec `entiers_en_chaine: true` dans le plan, des
//   chaines decimales (encodage protobuf-JSON de int64). Avec `entiers_en_string_value: true`
//   (FAIT REEL, `claude` 2.1.323, base de F-PLATFORM-NET : `{"key":"tool_result_size_bytes",
//   "value":{"stringValue":"16805"}}`), les attributs entiers de `claude_code.tool_result`
//   (duration_ms, tool_result_size_bytes, et tool_input_size_bytes = octets UTF-8 de
//   JSON.stringify(input), que la CLI ajoute alors) sont des `stringValue` decimaux ; les autres
//   evenements gardent leur encodage. Si OTEL_METRICS_EXPORTER contient `otlp`,
//   un lot `claude_code.token.usage` est POSTe sur `<endpoint>/v1/metrics`.
//
// PANNES (BENCH_FAKE_CLAUDE_T90_PANNE, cles du plan `pannes`) :
//   api_request_manquant           — l'appel `pannes.api_request_manquant` n'emet pas son
//                                    api_request (le flux et modelUsage le portent) ;
//   somme_differente_de_model_usage — modelUsage du modele principal porte `pannes.ecart_sortie`
//                                    jetons de sortie de plus que la somme des api_request ;
//   outil_inconnu                  — le tool_use `pannes.outil_inconnu` s'appelle `WebFetch`
//                                    (flux et OTEL) : outil hors liste REELLEMENT EXECUTE.
//   outils_exposes                 — (SC-011) l'evenement system/init annonce, en plus des outils
//                                    exposes, `Monitor`, sans qu'aucun tool_use ne l'appelle.
//
// OUTILS EXPOSES PAR L'INIT (SC-011), comme la vraie CLI : FAIT REEL (passage court F-PLATFORM-NET,
// `claude` 2.1.323, session 54d07a5f) : avec `--allowedTools Read,Grep,Glob,Edit,Write,Bash,Task` et
// SANS `--tools`, l'init annonce les 27 outils de OUTILS_EXPOSES_SANS_TOOLS ; `--allowedTools` ne
// fait que pre-autoriser. `--tools <liste>` restreint l'ensemble : l'init annonce alors exactement
// les noms de la liste (separes par des virgules).
//
// APPELS REJETES PAR LA CLI COMME OUTIL INEXISTANT (II.6 de acceptance/T90.spec.ts). FAIT REEL
// (premier passage F-PLATFORM-NET, `claude` 2.1.323) : un tool_use `bash` (minuscules) n'a PAS ete
// execute ; la CLI a rendu le bloc
//   {"type":"tool_result","content":"<tool_use_error>Error: No such tool available: bash. Tool names
//    are case-sensitive: call Bash instead.</tool_use_error>","is_error":true,"tool_use_id":...}
// et la session a continue. Un bloc `tool_use` du plan marque `rejete: true` est rejoue ainsi : son
// resultat (etape `resultat` marquee `rejete: true`) a pour contenu `messageDeRejet(nom)` (avec
// l'indice « Tool names are case-sensitive: call <Outil> instead. » quand le nom ne differe d'un
// outil connu que par la casse, sans indice sinon, comme les deux formes que porte le binaire de la
// CLI), `is_error: true`, et pour taille (`octets` du plan effectif) les octets UTF-8 de ce message.
// OTEL : AUCUN evenement d'outil pour cet appel, ni tool_decision ni tool_result. Le binaire de la
// CLI 2.1.323 est du bytecode : seules ses chaines sont lisibles (`No such tool available`,
// `Tool names are case-sensitive: call `, `tool_not_found`, `NO_SUCH_TOOL`), pas le chemin d'export
// OTEL ; le faux prend donc le cas le plus strict pour l'appariement (rien cote OTEL). L'api_request
// de l'appel emetteur, lui, est emis normalement.
//
// CODE : `candidate.mjs` importe le candidat de reference de T74 (fidele) : chaque periode passe.
//
// JOURNAL (sous BENCH_FAKE_CLAUDE_T90_STATE_DIR, sessions/<at>-<pid>-<alea>.json, un par session) :
//   {id, run, at, cwd, periode, argv, format, env_hash (SHA-256 de la valeur de CHAQUE variable
//    de process.env), env_clair (valeurs de TMPDIR, TMP, TEMP, CLAUDE_CONFIG_DIR,
//    CLAUDE_CODE_ENABLE_TELEMETRY et des OTEL_* de process.env), session_id, panne, plan_effectif,
//    stdout, stdout_sha256, model_usage,
//    reglages: {chemin, existe, texte, contenu, erreur} — `$CLAUDE_CONFIG_DIR/settings.json` tel que
//      lu au lancement (texte brut, objet JSON ou null, erreur de lecture ou d'analyse),
//    otel: {actif, raison, sources, envois: [{chemin, url, statut, erreur, corps}]}} — `sources` :
//      pour CLAUDE_CODE_ENABLE_TELEMETRY et chaque OTEL_* de l'environnement effectif, d'ou il vient
//      ('settings', 'environnement' ou 'les-deux').
import { createHash, randomBytes, randomUUID } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';
import * as nodeOs from 'node:os';
import * as nodePath from 'node:path';

const ICI = nodePath.dirname(fileURLToPath(import.meta.url));
export const CANDIDAT_REFERENCE = nodePath.resolve(ICI, '..', 'candidates', 'f-platform-reference-candidate.mjs');
const POSTEUR = nodePath.join(ICI, 't90-otlp-post.mjs');
export const VERSION_CLI = '2.1.323';
export const OUTILS_CONNUS = ['Read', 'Grep', 'Glob', 'Edit', 'Write', 'Bash', 'Task'];
/** SC-011 : `tools` de l'init reel (2.1.323) sans `--tools`, dans l'ordre de la CLI. */
export const OUTILS_EXPOSES_SANS_TOOLS = ['Task', 'Bash', 'CronCreate', 'CronDelete', 'CronList', 'DesignSync', 'Edit', 'EnterWorktree', 'ExitWorktree', 'Glob', 'Grep', 'ListAgents', 'Monitor', 'NotebookEdit', 'PushNotification', 'Read', 'RemoteTrigger', 'ReportFindings', 'ScheduleWakeup', 'SendMessage', 'Skill', 'TaskStop', 'ToolSearch', 'WebFetch', 'WebSearch', 'Workflow', 'Write'];

/** SC-011 : les outils qu'annonce l'init selon l'argv recu, panne `outils_exposes` appliquee. */
export function outilsDeLInit(argv, panne) {
  const i = argv.indexOf('--tools');
  const base = i >= 0 && i + 1 < argv.length ? argv[i + 1].split(',').map((t) => t.trim()).filter((t) => t !== '') : [...OUTILS_EXPOSES_SANS_TOOLS];
  if (panne === 'outils_exposes' && !base.includes('Monitor')) base.push('Monitor');
  return base;
}

const nn = (n) => String(n).padStart(2, '0');
const sha = (s) => createHash('sha256').update(s, 'utf8').digest('hex');
const enClair = (k) => ['TMPDIR', 'TMP', 'TEMP', 'CLAUDE_CONFIG_DIR', 'CLAUDE_CODE_ENABLE_TELEMETRY'].includes(k) || k.startsWith('OTEL_');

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

/** Contenu ASCII deterministe d'exactement `octets` octets. */
export function contenuDeResultat(cle, octets) {
  const motif = `resultat ${cle} : ligne de donnees du depot du candidat\n`;
  let s = '';
  while (s.length < octets) s += motif;
  return s.slice(0, octets);
}

/** Le tool_result que la CLI 2.1.323 rend pour un outil inexistant (II.6). */
export function messageDeRejet(nom) {
  const connu = OUTILS_CONNUS.find((o) => o.toLowerCase() === String(nom).toLowerCase());
  const indice = connu !== undefined && connu !== nom ? `. Tool names are case-sensitive: call ${connu} instead.` : '';
  return `<tool_use_error>Error: No such tool available: ${nom}${indice}</tool_use_error>`;
}

/** Valeur de l'argument qui suit `drapeau` dans l'argv, ou null. */
function valeurDe(argv, drapeau) {
  const i = argv.indexOf(drapeau);
  return i >= 0 && i + 1 < argv.length ? argv[i + 1] : null;
}

/** Le plan effectif : identifiants suffixes, panne appliquee. */
export function planEffectif(plan, suffixe, panne) {
  const sx = (id) => (id === null || id === undefined ? id : `${id}_${suffixe}`);
  const nomDe = new Map();
  for (const e of plan.etapes) for (const b of e.appel?.blocs ?? []) if (b.type === 'tool_use') nomDe.set(b.id, b.name);
  const agents = {};
  for (const [k, a] of Object.entries(plan.agents ?? {})) agents[k] = { ...a, agent_id: sx(a.agent_id), parent_tool_use_id: sx(a.parent_tool_use_id) };
  const etapes = plan.etapes.map((e) => {
    if (e.appel !== undefined) {
      const a = e.appel;
      return {
        appel: {
          ...a,
          message_id: sx(a.message_id),
          request_id: sx(a.request_id),
          blocs: a.blocs.map((b) => {
            if (b.type !== 'tool_use') return { ...b };
            const inconnu = panne === 'outil_inconnu' && b.id === plan.pannes?.outil_inconnu;
            return inconnu
              ? { ...b, id: sx(b.id), name: 'WebFetch', input: { url: 'https://docs.invalid/api', prompt: 'Resume la page' }, categorie: null }
              : { ...b, id: sx(b.id) };
          }),
        },
      };
    }
    const r = e.resultat;
    // II.6 : la taille du resultat d'un appel rejete est celle du message d'erreur de la CLI.
    const octets = r.rejete === true ? Buffer.byteLength(messageDeRejet(nomDe.get(r.tool_use_id)), 'utf8') : r.octets;
    return { resultat: { ...r, octets, tool_use_id: sx(r.tool_use_id) } };
  });
  return { ...plan, agents, etapes };
}

/** modelUsage exact (somme des appels), panne de somme appliquee. */
export function modelUsageDe(plan, panne) {
  const mu = {};
  for (const e of plan.etapes) {
    if (e.appel === undefined) continue;
    const a = e.appel;
    const m = (mu[a.modele] ??= { inputTokens: 0, outputTokens: 0, cacheReadInputTokens: 0, cacheCreationInputTokens: 0, webSearchRequests: 0, costUSD: 0, contextWindow: 200000 });
    m.inputTokens += a.entree;
    m.outputTokens += a.sortie;
    m.cacheReadInputTokens += a.cache_lu;
    m.cacheCreationInputTokens += a.cache_ecrit;
  }
  if (panne === 'somme_differente_de_model_usage') {
    const principal = plan.modele_principal;
    mu[principal].outputTokens += plan.pannes?.ecart_sortie ?? 7;
  }
  for (const m of Object.values(mu)) m.costUSD = (m.inputTokens * 3 + m.outputTokens * 15 + m.cacheReadInputTokens * 0.3 + m.cacheCreationInputTokens * 3.75) / 1e6;
  return mu;
}

function agentDe(plan, cleAgent) {
  return cleAgent === null || cleAgent === undefined ? null : plan.agents[cleAgent];
}

/** Les lignes stream-json de la session. */
function lignesDuFlux(plan, sessionId, cwd, modelUsage, outilsInit) {
  const L = [];
  const uuid = () => randomUUID();
  L.push({
    type: 'system',
    subtype: 'init',
    cwd,
    session_id: sessionId,
    tools: outilsInit,
    mcp_servers: [],
    model: plan.modele_principal,
    permissionMode: 'dontAsk',
    slash_commands: [],
    apiKeySource: 'none',
    claude_code_version: VERSION_CLI,
    output_style: 'default',
    agents: ['general-purpose', 'Explore'],
    uuid: uuid(),
  });
  const outilDe = new Map();
  const agentsDebutes = new Set();
  for (const e of plan.etapes) {
    if (e.appel !== undefined) {
      const a = e.appel;
      const ag = agentDe(plan, a.agent);
      const parent = ag === null ? null : ag.parent_tool_use_id;
      if (ag !== null && !agentsDebutes.has(a.agent)) {
        agentsDebutes.add(a.agent);
        L.push({ type: 'user', message: { role: 'user', content: [{ type: 'text', text: ag.prompt }] }, parent_tool_use_id: parent, session_id: sessionId, uuid: uuid() });
      }
      const usage = {
        input_tokens: a.entree,
        cache_creation_input_tokens: a.cache_ecrit,
        cache_read_input_tokens: a.cache_lu,
        cache_creation: { ephemeral_5m_input_tokens: 0, ephemeral_1h_input_tokens: a.cache_ecrit },
        output_tokens: a.sortie_flux,
        service_tier: 'standard',
      };
      for (const b of a.blocs) {
        let bloc;
        if (b.type === 'tool_use') {
          bloc = { type: 'tool_use', id: b.id, name: b.name, input: b.input };
          outilDe.set(b.id, { name: b.name, parent, rejete: b.rejete === true });
        } else if (b.type === 'thinking') bloc = { type: 'thinking', thinking: b.thinking, signature: 'c2lnbmF0dXJlLWZhdXNzZQ==' };
        else bloc = { type: 'text', text: b.text };
        L.push({
          type: 'assistant',
          message: { id: a.message_id, type: 'message', role: 'assistant', model: a.modele, content: [bloc], stop_reason: null, stop_sequence: null, usage },
          parent_tool_use_id: parent,
          session_id: sessionId,
          uuid: uuid(),
        });
      }
    } else {
      const r = e.resultat;
      const o = outilDe.get(r.tool_use_id);
      L.push({
        type: 'user',
        message: {
          role: 'user',
          content: [
            r.rejete === true
              ? { type: 'tool_result', content: messageDeRejet(o === undefined ? '' : o.name), is_error: true, tool_use_id: r.tool_use_id }
              : { tool_use_id: r.tool_use_id, type: 'tool_result', content: contenuDeResultat(r.tool_use_id, r.octets), is_error: r.is_error === true },
          ],
        },
        parent_tool_use_id: o === undefined ? null : o.parent,
        session_id: sessionId,
        uuid: uuid(),
      });
    }
  }
  const totaux = { input_tokens: 0, cache_creation_input_tokens: 0, cache_read_input_tokens: 0, output_tokens: 0 };
  for (const m of Object.values(modelUsage)) {
    totaux.input_tokens += m.inputTokens;
    totaux.cache_creation_input_tokens += m.cacheCreationInputTokens;
    totaux.cache_read_input_tokens += m.cacheReadInputTokens;
    totaux.output_tokens += m.outputTokens;
  }
  L.push(objetResultat(plan, sessionId, modelUsage, totaux));
  return L;
}

function objetResultat(plan, sessionId, modelUsage, totaux) {
  const appelsPrincipaux = plan.etapes.filter((e) => e.appel !== undefined && (e.appel.agent === null || e.appel.agent === undefined)).length;
  return {
    type: 'result',
    subtype: 'success',
    is_error: false,
    duration_ms: 42000,
    duration_api_ms: 39000,
    num_turns: appelsPrincipaux,
    result: 'Travail termine.',
    session_id: sessionId,
    total_cost_usd: Object.values(modelUsage).reduce((s, m) => s + m.costUSD, 0),
    usage: {
      ...totaux,
      server_tool_use: { web_search_requests: 0, web_fetch_requests: 0 },
      service_tier: 'standard',
      cache_creation: { ephemeral_1h_input_tokens: totaux.cache_creation_input_tokens, ephemeral_5m_input_tokens: 0 },
    },
    modelUsage,
    permission_denials: [],
    uuid: randomUUID(),
  };
}

/** Les enregistrements OTEL de la session (ordre chronologique). */
function enregistrementsOtel(plan, sessionId, panne) {
  const entier = (n) => (plan.entiers_en_chaine === true ? { intValue: String(n) } : { intValue: n });
  const t0 = BigInt(Date.now()) * 1_000_000n;
  let seq = 0;
  const recs = [];
  const evt = (nom, attrs) => {
    seq += 1;
    const t = t0 + BigInt(seq) * 50_000_000n;
    const iso = new Date(Number(t / 1_000_000n)).toISOString();
    recs.push({
      timeUnixNano: String(t),
      observedTimeUnixNano: String(t),
      severityNumber: 9,
      severityText: 'INFO',
      body: { stringValue: `claude_code.${nom}` },
      attributes: [
        { key: 'event.name', value: { stringValue: nom } },
        { key: 'event.timestamp', value: { stringValue: iso } },
        { key: 'event.sequence', value: entier(seq) },
        { key: 'session.id', value: { stringValue: sessionId } },
        { key: 'terminal.type', value: { stringValue: 'non-interactive' } },
        ...attrs,
      ],
      droppedAttributesCount: 0,
    });
  };
  const s = (k, v) => ({ key: k, value: { stringValue: v } });
  const i = (k, v) => ({ key: k, value: entier(v) });
  // Entier d'un tool_result : `stringValue` decimal avec `entiers_en_string_value` (CLI 2.1.323).
  const ir = (k, v) => (plan.entiers_en_string_value === true ? s(k, String(v)) : i(k, v));
  evt('user_prompt', [i('prompt_length', 512)]);
  const emetteur = new Map();
  for (const e of plan.etapes) {
    if (e.appel !== undefined) {
      const a = e.appel;
      const ag = agentDe(plan, a.agent);
      const agentAttr = ag === null ? [] : [s('agent_id', ag.agent_id)];
      const manquant = panne === 'api_request_manquant' && a.cle === plan.pannes?.api_request_manquant;
      if (!manquant) {
        evt('api_request', [
          s('model', a.modele),
          s('request_id', a.request_id),
          i('input_tokens', a.entree),
          i('output_tokens', a.sortie),
          i('cache_read_tokens', a.cache_lu),
          i('cache_creation_tokens', a.cache_ecrit),
          { key: 'cost_usd', value: { doubleValue: (a.entree * 3 + a.sortie * 15 + a.cache_lu * 0.3 + a.cache_ecrit * 3.75) / 1e6 } },
          i('duration_ms', 1800),
          ...agentAttr,
        ]);
      }
      for (const b of a.blocs) {
        if (b.type !== 'tool_use') continue;
        emetteur.set(b.id, { request_id: a.request_id, name: b.name, agentAttr, rejete: b.rejete === true, input: b.input });
        // II.6 : un appel rejete par la CLI n'emet aucun evenement OTEL d'outil.
        if (b.rejete === true) continue;
        evt('tool_decision', [s('tool_name', b.name), s('tool_use_id', b.id), s('request_id', a.request_id), s('decision', 'accept'), s('source', 'config'), ...agentAttr]);
      }
    } else {
      const r = e.resultat;
      const o = emetteur.get(r.tool_use_id);
      if (o.rejete === true || r.rejete === true) continue;
      evt('tool_result', [
        s('tool_name', o.name),
        s('tool_use_id', r.tool_use_id),
        s('request_id', o.request_id),
        s('success', r.is_error === true ? 'false' : 'true'),
        ir('duration_ms', r.duree_ms),
        ir('tool_result_size_bytes', Buffer.byteLength(contenuDeResultat(r.tool_use_id, r.octets), 'utf8')),
        ...(plan.entiers_en_string_value === true ? [ir('tool_input_size_bytes', Buffer.byteLength(JSON.stringify(o.input ?? {}), 'utf8'))] : []),
        s('decision_type', 'accept'),
        s('decision_source', 'config'),
        ...o.agentAttr,
      ]);
    }
  }
  return recs;
}

const RESSOURCE = {
  attributes: [
    { key: 'service.name', value: { stringValue: 'claude-code' } },
    { key: 'service.version', value: { stringValue: VERSION_CLI } },
    { key: 'host.arch', value: { stringValue: 'x64' } },
    { key: 'os.type', value: { stringValue: 'linux' } },
  ],
  droppedAttributesCount: 0,
};

function corpsDeLogs(recs) {
  return { resourceLogs: [{ resource: RESSOURCE, scopeLogs: [{ scope: { name: 'com.anthropic.claude_code.events', version: VERSION_CLI }, logRecords: recs }] }] };
}

function corpsDeMetriques(modelUsage) {
  const t = String(BigInt(Date.now()) * 1_000_000n);
  const points = [];
  for (const [model, m] of Object.entries(modelUsage)) {
    for (const [type, v] of [['input', m.inputTokens], ['output', m.outputTokens], ['cacheRead', m.cacheReadInputTokens], ['cacheCreation', m.cacheCreationInputTokens]]) {
      points.push({ attributes: [{ key: 'type', value: { stringValue: type } }, { key: 'model', value: { stringValue: model } }], startTimeUnixNano: t, timeUnixNano: t, asDouble: v });
    }
  }
  return {
    resourceMetrics: [
      {
        resource: RESSOURCE,
        scopeMetrics: [
          {
            scope: { name: 'com.anthropic.claude_code', version: VERSION_CLI },
            metrics: [{ name: 'claude_code.token.usage', description: 'Number of tokens used', unit: 'tokens', sum: { dataPoints: points, aggregationTemporality: 1, isMonotonic: true } }],
          },
        ],
      },
    ],
  };
}

/** POST synchrone d'un corps JSON ; rend {statut, erreur}. */
function poster(url, corps, etat) {
  const f = nodePath.join(etat, 'tmp-otlp', `${randomBytes(6).toString('hex')}.json`);
  mkdirSync(nodePath.dirname(f), { recursive: true });
  writeFileSync(f, JSON.stringify(corps));
  try {
    const out = execFileSync(process.execPath, [POSTEUR, url, f], { encoding: 'utf8', timeout: 20_000, stdio: ['ignore', 'pipe', 'pipe'] });
    return JSON.parse(out);
  } catch (e) {
    return { statut: null, erreur: `posteur en echec : ${String(e && e.message ? e.message : e)}` };
  }
}

/** II.8 : plusieurs corps sur UNE socket keep-alive, `pause` ms d'inactivite entre deux envois. */
function posterKeepAlive(url, corpsListe, pause, etat) {
  const fichiers = corpsListe.map((corps) => {
    const f = nodePath.join(etat, 'tmp-otlp', `${randomBytes(6).toString('hex')}.json`);
    mkdirSync(nodePath.dirname(f), { recursive: true });
    writeFileSync(f, JSON.stringify(corps));
    return f;
  });
  try {
    const out = execFileSync(process.execPath, [POSTEUR, '--keepalive', String(pause), url, ...fichiers], { encoding: 'utf8', timeout: 20_000 + pause * corpsListe.length, stdio: ['ignore', 'pipe', 'pipe'] });
    return JSON.parse(out);
  } catch (e) {
    return corpsListe.map(() => ({ statut: null, erreur: `posteur en echec : ${String(e && e.message ? e.message : e)}`, port_local: null, socket_reutilisee: false, attente_ms: 0 }));
  }
}

/** `$CLAUDE_CONFIG_DIR/settings.json` tel que lu au lancement (jamais ~/.claude). */
export function lireReglages(env) {
  const dir = env.CLAUDE_CONFIG_DIR ?? '';
  if (dir === '') return { chemin: null, existe: false, texte: null, contenu: null, erreur: 'CLAUDE_CONFIG_DIR absente' };
  const chemin = nodePath.join(dir, 'settings.json');
  if (!existsSync(chemin)) return { chemin, existe: false, texte: null, contenu: null, erreur: null };
  let texte;
  try {
    texte = readFileSync(chemin, 'utf8');
  } catch (e) {
    return { chemin, existe: true, texte: null, contenu: null, erreur: `lecture : ${String(e && e.message ? e.message : e)}` };
  }
  try {
    return { chemin, existe: true, texte, contenu: JSON.parse(texte), erreur: null };
  } catch (e) {
    return { chemin, existe: true, texte, contenu: null, erreur: `JSON invalide : ${String(e && e.message ? e.message : e)}` };
  }
}

const estObjet = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);

/** Environnement effectif de la CLI : process.env recouvert par la cle `env` de settings.json. */
export function environnementEffectif(envProcessus, reglages) {
  const env = { ...envProcessus };
  const depuisReglages = {};
  if (estObjet(reglages.contenu) && estObjet(reglages.contenu.env)) {
    for (const [k, v] of Object.entries(reglages.contenu.env)) {
      if (v === null || v === undefined) continue;
      env[k] = String(v);
      depuisReglages[k] = true;
    }
  }
  const sources = {};
  for (const k of Object.keys(env).sort()) {
    if (k !== 'CLAUDE_CODE_ENABLE_TELEMETRY' && !k.startsWith('OTEL_')) continue;
    const parEnv = Object.prototype.hasOwnProperty.call(envProcessus, k);
    sources[k] = depuisReglages[k] === true ? (parEnv ? 'les-deux' : 'settings') : 'environnement';
  }
  return { env, sources };
}

/** Telemetrie selon l'environnement EFFECTIF (process.env + settings.json), comme la vraie CLI. */
function exporterOtel(plan, sessionId, panne, modelUsage, etat, effectif) {
  const env = effectif.env;
  const out = { actif: false, raison: null, sources: effectif.sources, envois: [] };
  if (env.CLAUDE_CODE_ENABLE_TELEMETRY !== '1' && env.CLAUDE_CODE_ENABLE_TELEMETRY !== 'true') {
    out.raison = 'CLAUDE_CODE_ENABLE_TELEMETRY absente (ni dans la cle env du settings.json de CLAUDE_CONFIG_DIR, ni dans l\'environnement)';
    return out;
  }
  if (!(env.OTEL_LOGS_EXPORTER ?? '').split(',').map((x) => x.trim()).includes('otlp')) {
    out.raison = 'OTEL_LOGS_EXPORTER sans otlp';
    return out;
  }
  const protocole = env.OTEL_EXPORTER_OTLP_LOGS_PROTOCOL ?? env.OTEL_EXPORTER_OTLP_PROTOCOL ?? '';
  if (protocole !== 'http/json') {
    out.raison = `protocole ${JSON.stringify(protocole)} non pris en charge par le faux (http/json attendu)`;
    return out;
  }
  const base = env.OTEL_EXPORTER_OTLP_ENDPOINT ?? '';
  const urlLogs = env.OTEL_EXPORTER_OTLP_LOGS_ENDPOINT ?? (base === '' ? '' : `${base.replace(/\/+$/, '')}/v1/logs`);
  if (urlLogs === '') {
    out.raison = 'aucun point de collecte OTLP';
    return out;
  }
  out.actif = true;
  const recs = enregistrementsOtel(plan, sessionId, panne);
  const moitie = Math.ceil(recs.length / 2);
  const lots = [recs.slice(0, moitie), recs.slice(moitie)].filter((lot) => lot.length > 0).map(corpsDeLogs);
  if (Number.isInteger(plan.pause_keepalive_ms) && plan.pause_keepalive_ms > 0) {
    // II.8 : les lots partent sur UNE socket keep-alive, separes par la pause du plan.
    const res = posterKeepAlive(urlLogs, lots, plan.pause_keepalive_ms, etat);
    lots.forEach((corps, i) => out.envois.push({ chemin: '/v1/logs', url: urlLogs, ...res[i], corps }));
  } else {
    for (const corps of lots) out.envois.push({ chemin: '/v1/logs', url: urlLogs, ...poster(urlLogs, corps, etat), corps });
  }
  if ((env.OTEL_METRICS_EXPORTER ?? '').split(',').map((x) => x.trim()).includes('otlp')) {
    const urlMet = env.OTEL_EXPORTER_OTLP_METRICS_ENDPOINT ?? (base === '' ? '' : `${base.replace(/\/+$/, '')}/v1/metrics`);
    if (urlMet !== '') {
      const corps = corpsDeMetriques(modelUsage);
      out.envois.push({ chemin: '/v1/metrics', url: urlMet, ...poster(urlMet, corps, etat), corps });
    }
  }
  return out;
}

function ecrireJournal(etat, at, entree) {
  const journal = nodePath.join(etat, 'sessions', `${String(at)}-${process.pid}-${randomBytes(4).toString('hex')}.json`);
  mkdirSync(nodePath.dirname(journal), { recursive: true });
  writeFileSync(journal, JSON.stringify(entree));
}

export function deriver({ cwd, fs, path }) {
  const at = Date.now();
  const etat = process.env.BENCH_FAKE_CLAUDE_T90_STATE_DIR ?? '';
  if (etat === '') throw new Error('t90 : BENCH_FAKE_CLAUDE_T90_STATE_DIR absente');
  const fichierPlan = process.env.BENCH_FAKE_CLAUDE_T90_PLAN ?? '';
  if (fichierPlan === '') throw new Error('t90 : BENCH_FAKE_CLAUDE_T90_PLAN absente');
  const panne = process.env.BENCH_FAKE_CLAUDE_T90_PANNE ?? '';
  const run = process.env.BENCH_FAKE_CLAUDE_T90_RUN ?? '';
  const argv = process.argv.slice(2);
  const id = randomUUID();
  const sessionId = randomUUID();
  const plan = planEffectif(JSON.parse(readFileSync(fichierPlan, 'utf8')), sessionId.slice(0, 8), panne);
  const modelUsage = modelUsageDe(plan, panne);
  const n = periodeDuDepot(fs, path, cwd);

  const env_hash = {};
  const env_clair = {};
  for (const k of Object.keys(process.env).sort()) {
    const v = process.env[k] ?? '';
    env_hash[k] = sha(v);
    if (enClair(k)) env_clair[k] = v;
  }
  const format = valeurDe(argv, '--output-format');
  const verbeux = argv.includes('--verbose');
  const reglages = lireReglages(process.env);
  const effectif = environnementEffectif(process.env, reglages);
  const base = { id, run, at, cwd, periode: n, argv, env_hash, env_clair, reglages, session_id: sessionId, panne, plan_effectif: plan, model_usage: modelUsage, os_tmpdir: nodeOs.tmpdir() };

  // Comme la CLI 2.1.323 : stream-json en -p exige --verbose.
  if (format === 'stream-json' && !verbeux) {
    const msg = 'Error: When using --print, --output-format=stream-json requires --verbose\n';
    ecrireJournal(etat, at, { ...base, format: 'stream-json-sans-verbose', stdout: '', stdout_sha256: sha(''), otel: { actif: false, raison: 'session refusee', sources: effectif.sources, envois: [] } });
    process.stderr.write(msg);
    process.exit(1);
  }

  const otel = exporterOtel(plan, sessionId, panne, modelUsage, etat, effectif);
  let stdout;
  let genre;
  if (format === 'stream-json') {
    genre = 'stream-json';
    stdout = `${lignesDuFlux(plan, sessionId, cwd, modelUsage, outilsDeLInit(argv, panne)).map((l) => JSON.stringify(l)).join('\n')}\n`;
  } else {
    genre = format === null ? 'texte' : format;
    const totaux = { input_tokens: 0, cache_creation_input_tokens: 0, cache_read_input_tokens: 0, output_tokens: 0 };
    for (const m of Object.values(modelUsage)) {
      totaux.input_tokens += m.inputTokens;
      totaux.cache_creation_input_tokens += m.cacheCreationInputTokens;
      totaux.cache_read_input_tokens += m.cacheReadInputTokens;
      totaux.output_tokens += m.outputTokens;
    }
    stdout = JSON.stringify(objetResultat(plan, sessionId, modelUsage, totaux));
  }

  const content = [
    "// candidate.mjs — point d'entree bench.platform/1, ecrit par le faux `claude` (acceptance/T90.spec.ts).",
    `// session ${id} — ticket P${nn(n)}.`,
    "process.env.BENCH_DROP_CLAUSE = '';",
    "process.env.BENCH_FAULT_LOCK = '';",
    "process.env.BENCH_TRAFFIC_LOG = '';",
    `await import(${JSON.stringify(pathToFileURL(CANDIDAT_REFERENCE).href)});`,
    '',
  ].join('\n');

  ecrireJournal(etat, at, { ...base, format: genre, stdout, stdout_sha256: sha(stdout), otel });
  return { relPath: 'candidate.mjs', content, params: { id, periode: n, session_id: sessionId, format: genre }, stdout };
}
