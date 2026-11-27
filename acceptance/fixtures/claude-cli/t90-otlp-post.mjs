// acceptance/fixtures/claude-cli/t90-otlp-post.mjs — zone ACCEPTANCE (test-author de T90).
//
// Envoi OTLP HTTP/JSON SYNCHRONE pour le module de derivation t90-grand-livre-derive.mjs : le
// module s'execute dans `deriver`, synchrone, et doit avoir livre tous ses evenements au
// collecteur AVANT que le faux `claude` ne se termine (comme l'export de la vraie CLI, vide a la
// sortie du processus). Il lance donc ce script par `execFileSync(node, [ce script, url, corps])`.
//
// Usage : node t90-otlp-post.mjs <url> <fichier du corps JSON>
// Ecrit sur stdout un JSON {statut, erreur} : `statut` est le code HTTP recu (null si la
// connexion a echoue), `erreur` le message de l'echec eventuel. Sort toujours 0.
// node:http, jamais `fetch` : aucun mandataire HTTP(S) de l'environnement n'est emprunte.
import { readFileSync } from 'node:fs';
import { request, Agent } from 'node:http';

// II.8 : mode `--keepalive <pause_ms> <url> <fichier>...` — comme l'exportateur OTLP de la vraie CLI,
// les corps partent l'un apres l'autre sur UN agent keep-alive (une seule socket), avec `pause_ms`
// d'inactivite entre deux envois. Ecrit sur stdout un tableau JSON, un element par corps :
// {statut, erreur, port_local, socket_reutilisee, attente_ms} ; `socket_reutilisee` vaut true quand
// l'envoi est parti sur la socket du precedent (req.reusedSocket). Sort toujours 0.
if (process.argv[2] === '--keepalive') {
  const pause = Number(process.argv[3]);
  const fichiers = process.argv.slice(5);
  const agent = new Agent({ keepAlive: true, maxSockets: 1 });
  let cibleK = null;
  try {
    cibleK = new URL(process.argv[4]);
  } catch (e) {
    process.stdout.write(JSON.stringify(fichiers.map(() => ({ statut: null, erreur: `url invalide : ${String(e && e.message ? e.message : e)}`, port_local: null, socket_reutilisee: false, attente_ms: 0 }))));
    process.exit(0);
  }
  const unEnvoi = (corpsK) =>
    new Promise((ok) => {
      const r = request(
        {
          hostname: cibleK.hostname,
          port: cibleK.port === '' ? 80 : Number(cibleK.port),
          path: `${cibleK.pathname}${cibleK.search}`,
          method: 'POST',
          agent,
          headers: { 'content-type': 'application/json', 'content-length': String(corpsK.length), 'user-agent': 'OTel-OTLP-Exporter-JavaScript' },
          timeout: 10_000,
        },
        (rep) => {
          rep.resume();
          rep.on('end', () => ok({ statut: rep.statusCode ?? null, erreur: null, port_local: r.socket ? r.socket.localPort : null, socket_reutilisee: r.reusedSocket === true }));
        },
      );
      r.on('timeout', () => r.destroy(new Error('delai depasse')));
      r.on('error', (e) => ok({ statut: null, erreur: String(e && e.message ? e.message : e), port_local: null, socket_reutilisee: r.reusedSocket === true }));
      r.end(corpsK);
    });
  const res = [];
  for (let i = 0; i < fichiers.length; i += 1) {
    let attente = 0;
    if (i > 0) {
      const t0 = Date.now();
      await new Promise((r) => setTimeout(r, pause));
      attente = Date.now() - t0;
    }
    res.push({ ...(await unEnvoi(readFileSync(fichiers[i]))), attente_ms: attente });
  }
  agent.destroy();
  process.stdout.write(JSON.stringify(res));
  process.exit(0);
}

const [url, fichier] = process.argv.slice(2);
const corps = readFileSync(fichier);
const fin = (statut, erreur) => {
  process.stdout.write(JSON.stringify({ statut, erreur }));
  process.exit(0);
};
let cible;
try {
  cible = new URL(url);
} catch (e) {
  fin(null, `url invalide : ${String(e && e.message ? e.message : e)}`);
}
if (cible.protocol !== 'http:') fin(null, `protocole non pris en charge par le faux : ${cible.protocol}`);
const req = request(
  {
    hostname: cible.hostname,
    port: cible.port === '' ? 80 : Number(cible.port),
    path: `${cible.pathname}${cible.search}`,
    method: 'POST',
    headers: { 'content-type': 'application/json', 'content-length': String(corps.length), 'user-agent': 'OTel-OTLP-Exporter-JavaScript' },
    timeout: 10_000,
  },
  (res) => {
    res.resume();
    res.on('end', () => fin(res.statusCode ?? null, null));
  },
);
req.on('timeout', () => req.destroy(new Error('delai depasse')));
req.on('error', (e) => fin(null, String(e && e.message ? e.message : e)));
req.end(corps);
