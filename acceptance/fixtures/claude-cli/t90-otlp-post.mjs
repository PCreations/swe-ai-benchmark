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
import { request } from 'node:http';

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
