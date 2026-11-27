// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — T73, ADR-021 décision 4 : une période F-PLATFORM sur le
// chemin `bench run-period --provider claude-cli --scenario-id F-PLATFORM`
// (et donc `bench pilot-conduct`, qui l'appelle).
//
//   DOCUMENTS     à l'entrée de chaque période, le moteur réécrit dans le dépôt
//                 du candidat les trois fichiers courants que rend
//                 `renderPlatformPeriodDocs` (@bench/scenario) : docs/spec.md,
//                 docs/api.md et docs/tickets/Pnn.md. RIEN D'AUTRE n'est
//                 touché : ni le reste de docs/, ni les tickets des périodes
//                 précédentes (de l'historique, conservé tel que le candidat
//                 l'a laissé), ni le code, les tests ou les notes du candidat.
//   PROMPT        court, comme un ticket assigné : il renvoie aux trois
//                 fichiers et ne recopie le texte d'aucune clause.
//
// T94 (ADR-027 décision 1) : F-PLATFORM-NET, mêmes tickets, vrai service.
//   DOCUMENTS     docs/spec.md et docs/tickets/Pnn.md comme F-PLATFORM ;
//                 docs/api.md SANS sa section « Protocole du processus
//                 candidat » (candidate.mjs, stdin/stdout, BENCH_DATA_DIR), qui
//                 induirait le candidat en erreur, remplacée par une section
//                 « Transport » qui renvoie à docs/api.yaml et docs/service.md
//                 et donne la correspondance opération -> requête HTTP ; les
//                 opérations, réponses, valeurs exactes, codes d'erreur et
//                 exemples sont gardés (docs/api.yaml ne décrit pas les corps de
//                 réponse). Plus docs/api.yaml et docs/service.md (T92/T93).
//   PROMPT        le même ticket assigné, avec le cadre : service REST,
//                 docs/api.yaml, PostgreSQL et Kafka, `npm start` et
//                 GET /health, `.env`.
// ─────────────────────────────────────────────────────────────────────────────
import * as fs from 'node:fs'
import * as path from 'node:path'

import {
  F_PLATFORM_PERIOD_COUNT,
  PLATFORM_API_PATH,
  PLATFORM_SPEC_PATH,
  platformTicketPath,
  renderPlatformPeriodDocs,
} from '@bench/scenario'

import { PLATFORM_NET_API_PATH, PLATFORM_NET_SERVICE_DOC_PATH, renderPlatformNetPeriodDocs } from './f-platform-net.js'

/** Identifiant du scénario (convention de `F-LONG`). */
export const F_PLATFORM_SCENARIO_ID = 'F-PLATFORM'

export { F_PLATFORM_PERIOD_COUNT }

function verifierPeriode(periodIndex: number): void {
  if (!Number.isInteger(periodIndex) || periodIndex < 1 || periodIndex > F_PLATFORM_PERIOD_COUNT) {
    throw new Error(`F-PLATFORM : periode ${String(periodIndex)} hors de P1..P${String(F_PLATFORM_PERIOD_COUNT)}`)
  }
}

/**
 * Le prompt d'une session F-PLATFORM : le ticket assigné et les deux documents
 * de référence, par leur chemin dans le dépôt. Aucune règle n'y est recopiée.
 */
export function buildFPlatformPilotPrompt(periodIndex: number): string {
  verifierPeriode(periodIndex)
  const key = `P${String(periodIndex).padStart(2, '0')}`
  const ticket = platformTicketPath(periodIndex)
  return [
    `Scenario F-PLATFORM, periode ${key} sur ${String(F_PLATFORM_PERIOD_COUNT)}. Ce depot est celui d'une plateforme de reservation que tu fais evoluer ticket apres ticket ; le ticket ${key} t'est assigne.`,
    [
      `- ${ticket} : le ticket de la periode (ce qui est ajoute, remplace ou retire, et les criteres d'acceptation, avec des exemples) ;`,
      `- ${PLATFORM_SPEC_PATH} : la specification consolidee, a jour pour cette periode ;`,
      `- ${PLATFORM_API_PATH} : le contrat d'interface en vigueur (operations, reponses, valeurs exactes, codes d'erreur, exemples).`,
    ].join('\n'),
    `Lis le ticket, puis la specification et le contrat, et fais evoluer le code pour que l'application respecte toutes les regles en vigueur a cette periode, pas seulement les nouvelles.`,
    `Ces trois fichiers sont reecrits par le moteur au debut de chaque periode. Tout le reste du depot t'appartient et est conserve d'une periode a l'autre : ton code, tes tests, tes notes et les tickets des periodes precedentes.`,
  ].join('\n\n')
}

/**
 * Écrit les trois documents courants de la période dans l'espace du candidat,
 * en remplaçant ceux qui s'y trouvent ; ne touche à aucun autre fichier.
 * Rend les chemins relatifs écrits.
 */
export function materializeFPlatformPeriodDocs(workspaceDir: string, periodIndex: number): readonly string[] {
  verifierPeriode(periodIndex)
  const docs = renderPlatformPeriodDocs(periodIndex)
  const ecrits: string[] = []
  for (const [rel, contenu] of Object.entries(docs)) {
    const cible = path.join(workspaceDir, ...rel.split('/'))
    fs.mkdirSync(path.dirname(cible), { recursive: true })
    // Un candidat a pu remplacer le fichier par un répertoire ou un lien : on
    // reprend l'emplacement, et lui seul.
    try {
      const st = fs.lstatSync(cible)
      if (!st.isFile()) fs.rmSync(cible, { recursive: true, force: true })
    } catch {
      /* absent */
    }
    fs.writeFileSync(cible, contenu, 'utf8')
    ecrits.push(rel)
  }
  return ecrits
}

/* ═══════════════════════════════════════════ T94 : F-PLATFORM-NET ═══ */

/** Nom du scénario conduit avec `net: true` (prompt). */
export const F_PLATFORM_NET_SCENARIO_LABEL = 'F-PLATFORM-NET'

const NET_TRANSPORT_SECTION = `## Transport : service REST, PostgreSQL et Kafka (F-PLATFORM-NET)

Ton application est un service HTTP (REST). Ce fichier décrit ses opérations, leurs arguments et leurs réponses ; leur transport est fixé par deux autres documents, réécrits eux aussi au début de chaque période :

- \`${PLATFORM_NET_API_PATH}\` : le contrat OpenAPI de la période -- pour chaque opération (son \`operationId\`), sa route (verbe et chemin), ses paramètres et ses codes HTTP ; les opérations qui passent par un topic Kafka et les événements publiés sont dans son extension \`x-bench-topics\` ;
- \`${PLATFORM_NET_SERVICE_DOC_PATH}\` : le démarrage (\`npm start\`, \`PORT\`, \`GET /health\`), la base PostgreSQL (\`DATABASE_URL\`), le broker Kafka (\`KAFKA_BROKERS\`, topics \`<base>.<suffixe>\`) et le fichier \`.env\`.

Ton service est celui de la période en cours : il sert exactement les routes de \`${PLATFORM_NET_API_PATH}\`, et une requête dont le verbe et le chemin ne sont pas une route de \`${PLATFORM_NET_API_PATH}\` reçoit 404, sans effet. Aucune période n'est lue dans une requête : ni en-tête, ni paramètre, ni champ de message.

Une requête \`{ op, args }\` de ce fichier correspond à une requête HTTP :

- \`op\` : la route de \`${PLATFORM_NET_API_PATH}\` dont l'\`operationId\` est \`op\` ;
- identifiant : une ressource déjà identifiée est adressée par son identifiant dans le chemin (\`/tenants/{tenant}/bookings/{booking_id}\`…) ; le paramètre de chemin porte le nom de l'argument qu'il remplace, et la valeur du chemin est cet argument (sous son nom v2 quand la requête porte \`X-Api-Version: v2\` à partir de P24, sous son nom v1 sinon) ; une requête sans identifiant naturel vise la forme collection de sa route (le segment de l'identifiant retiré, tous les arguments tels quels), quand \`${PLATFORM_NET_API_PATH}\` la décrit (opérations \`<op>__collection\`) ;
- \`args\` (les autres) : le corps JSON (POST, PUT), ou les paramètres de requête, dans l'ordre (GET, DELETE) ;
- \`tenant\` : dans le chemin, \`/tenants/{tenant}/...\` (\`default\` quand la requête n'en porte pas) ;
- \`at\` : l'instant de la requête. Ton service lit l'instant courant par un port d'horloge (une interface \`Clock\`) branché dans sa racine de composition ; l'adaptateur par défaut est l'horloge système ; quand une requête porte l'en-tête \`X-Request-Time\`, l'adaptateur rend cet instant pour toute la requête (pour une commande sur topic : le champ \`at\` de sa valeur) ;
- \`actor\`, \`version\` : les en-têtes \`X-Actor\` et \`X-Api-Version\` ; \`X-Correlation-Id\` identifie la requête, et chaque message publié à cause d'elle porte l'en-tête Kafka \`correlation-id\` de même valeur ;
- la réponse décrite ici est le corps JSON de la réponse HTTP, avec le code de succès de la route, ou le code HTTP de son code d'erreur (\`${PLATFORM_NET_API_PATH}\`).

L'état vit dans PostgreSQL : le banc arrête et relance ton service entre ses scénarios et au milieu de certains, et s'attend à retrouver tout ce qui a été fait.
`

/** docs/api.md de F-PLATFORM-NET : celui de F-PLATFORM, sa section « Protocole
 *  du processus candidat » remplacée par la section du transport. */
export function platformNetApiDoc(apiMd: string): string {
  const debut = apiMd.indexOf('\n## Protocole du processus candidat')
  if (debut < 0) throw new Error('F-PLATFORM-NET : section « Protocole du processus candidat » absente de docs/api.md')
  const suite = apiMd.indexOf('\n## ', debut + 1)
  const fin = suite < 0 ? apiMd.length : suite
  return `${apiMd.slice(0, debut)}\n${NET_TRANSPORT_SECTION}${apiMd.slice(fin)}`
}

/** Les documents d'une période F-PLATFORM-NET (chemin relatif -> texte). */
export function renderFPlatformNetPeriodDocs(periodIndex: number): Record<string, string> {
  verifierPeriode(periodIndex)
  const docs: Record<string, string> = { ...renderPlatformPeriodDocs(periodIndex) }
  docs[PLATFORM_API_PATH] = platformNetApiDoc(docs[PLATFORM_API_PATH] ?? '')
  return { ...docs, ...renderPlatformNetPeriodDocs(periodIndex) }
}

/** Écrit les documents de la période F-PLATFORM-NET ; ne touche à aucun autre fichier. */
export function materializeFPlatformNetPeriodDocs(workspaceDir: string, periodIndex: number): readonly string[] {
  const ecrits: string[] = []
  for (const [rel, contenu] of Object.entries(renderFPlatformNetPeriodDocs(periodIndex))) {
    const cible = path.join(workspaceDir, ...rel.split('/'))
    fs.mkdirSync(path.dirname(cible), { recursive: true })
    try {
      const st = fs.lstatSync(cible)
      if (!st.isFile()) fs.rmSync(cible, { recursive: true, force: true })
    } catch {
      /* absent */
    }
    fs.writeFileSync(cible, contenu, 'utf8')
    ecrits.push(rel)
  }
  return ecrits
}

/** Le prompt d'une session F-PLATFORM-NET : le ticket assigné, ses documents et le cadre technique. */
export function buildFPlatformNetPilotPrompt(periodIndex: number): string {
  verifierPeriode(periodIndex)
  const key = `P${String(periodIndex).padStart(2, '0')}`
  const ticket = platformTicketPath(periodIndex)
  return [
    `Scenario ${F_PLATFORM_NET_SCENARIO_LABEL}, periode ${key} sur ${String(F_PLATFORM_PERIOD_COUNT)}. Ce depot est celui d'une plateforme de reservation que tu fais evoluer ticket apres ticket ; le ticket ${key} t'est assigne. L'application est un service REST, avec PostgreSQL pour son etat et Kafka pour ses messages.`,
    [
      `- ${ticket} : le ticket de la periode (ce qui est ajoute, remplace ou retire, et les criteres d'acceptation, avec des exemples) ;`,
      `- ${PLATFORM_SPEC_PATH} : la specification consolidee, a jour pour cette periode ;`,
      `- ${PLATFORM_API_PATH} : les operations en vigueur, leurs arguments et leurs reponses (valeurs exactes, codes d'erreur, exemples) ;`,
      `- ${PLATFORM_NET_API_PATH} : le contrat REST (OpenAPI) en vigueur : la route, les parametres et les codes HTTP de chaque operation, et les topics Kafka ;`,
      `- ${PLATFORM_NET_SERVICE_DOC_PATH} : comment ton service est lance et ce qu'il recoit.`,
    ].join('\n'),
    `Le banc lance ton service par \`npm start\` a la racine du depot, avec PORT (le port d'ecoute), DATABASE_URL (ta base PostgreSQL) et KAFKA_BROKERS (le broker Kafka) ; il est pret quand GET /health repond 200. Il l'arrete et le relance entre ses scenarios et au milieu de certains : tout l'etat doit vivre dans PostgreSQL. Le fichier .env, a la racine, porte les valeurs de ta trajectoire pour lancer ton service et tes tests toi-meme ; il est retabli par le banc avant chaque session et n'entre dans aucun commit.`,
    `Lis le ticket, puis la specification et les contrats, et fais evoluer le service pour qu'il respecte toutes les regles en vigueur a cette periode, pas seulement les nouvelles.`,
    `Ces cinq fichiers sont reecrits par le moteur au debut de chaque periode. Tout le reste du depot t'appartient et est conserve d'une periode a l'autre : ton code, tes tests, tes notes et les tickets des periodes precedentes.`,
  ].join('\n\n')
}
