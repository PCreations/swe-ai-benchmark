// Ce que le banc ecrit pour le candidat : la demande d'une etape (difference de
// clauses, de contrat et d'ecrans), le contrat OpenAPI, la note de lancement,
// le suivi `tracker/`, et les consignes des sessions. Aucune specification
// consolidee n'est ecrite : docs/spec.md et docs/api.md de NET ne sont lus
// qu'en memoire, pour en extraire les precisions et les exemples des clauses
// de la demande.
import * as fs from 'node:fs'
import * as path from 'node:path'

import { clauseTextOfSpec, PLATFORM_SPEC_PATH, platformTicketPath, renderPlatformPeriodDocs, withMethodInstruction, type PlatformClause } from './bricks.js'
import { contractOf, type StepPlan } from './plan.js'
import type { UiOracle } from './ui.js'
import { rmrf, writeFileEnsured } from './util.js'

export const TRACKER_DIR = 'tracker'
export const API_PATH = 'docs/api.yaml'
export const UI_PATH = 'docs/ui.md'
export const SERVICE_PATH = 'docs/service.md'
export const RECETTE_REPORT = 'recette.json'
export const QA_REPORT_FILE = 'rapport-qa.md'
export const ticketPath = (key: string): string => `${TRACKER_DIR}/tickets/${key}.md`
export const backlogPath = (key: string): string => `${TRACKER_DIR}/backlog/${key}.json`

/* ───────────────────────────────── lecture des documents NET (en memoire) ── */

const netDocs = new Map<number, Record<string, string>>()
function docsOf(k: number): Record<string, string> {
  let d = netDocs.get(k)
  if (d === undefined) {
    d = renderPlatformPeriodDocs(k)
    netDocs.set(k, d)
  }
  return d
}
const netTicket = (k: number): string => docsOf(k)[platformTicketPath(k)] ?? ''
const periodOf = (c: PlatformClause): number => Number(c.enters.slice(1))

/** Section `### <id>` du ticket NET de la periode d'entree de la clause : texte et exemples. */
function netSection(c: PlatformClause): { text: string; examples: string } {
  const lines = netTicket(periodOf(c)).split('\n')
  const i = lines.findIndex((l) => l === `### ${c.id}` || l.startsWith(`### ${c.id} `))
  if (i < 0) return { text: c.text, examples: '' }
  let j = i + 1
  while (j < lines.length && !(lines[j] as string).startsWith('### ')) j += 1
  const body = lines.slice(i + 1, j).join('\n')
  const e = body.indexOf('Exemples :')
  return e < 0 ? { text: body.trim(), examples: '' } : { text: body.slice(0, e).trim(), examples: body.slice(e).trim() }
}

/** La puce « - id — premiere phrase » du ticket NET, sans l'identifiant. */
function netHeadline(c: PlatformClause): string {
  const l = netTicket(periodOf(c)).split('\n').find((x) => x.startsWith(`- ${c.id} — `))
  return l !== undefined ? l.slice(`- ${c.id} — `.length) : c.text.split(/(?<=[.:])\s/)[0] ?? c.text
}

/** Les precisions d'une clause (passe de clarification) : elles ne figurent que dans docs/spec.md de NET. */
export function precisionsOf(c: PlatformClause, k: number): string {
  const spec = docsOf(k)[PLATFORM_SPEC_PATH] ?? ''
  const lines = spec.split('\n')
  const i = lines.findIndex((x) => x.trim() === `## ${c.id}`)
  if (i < 0) return ''
  const block: string[] = []
  for (let n = i + 1; n < lines.length && !(lines[n] as string).startsWith('## '); n += 1) block.push(lines[n] as string)
  const p = block.findIndex((x) => x.trim().startsWith('Précisions :'))
  return p < 0 ? '' : block.slice(p).join('\n').trim()
}

/** Texte d'une regle pour un signalement ou un rapport : son texte, tel que la source de clauses le porte. */
export function ruleText(c: PlatformClause, k: number): string {
  return clauseTextOfSpec(docsOf(k)[PLATFORM_SPEC_PATH] ?? '', c.id) ?? c.text
}

function opsOfSection(c: PlatformClause): string[] {
  return [...netSection(c).examples.matchAll(/"op": "([A-Za-z0-9_]+)"/g)].map((m) => m[1] as string)
}

/** Exemples a jour (modele de la periode cible) des operations donnees : section « Exemples » de docs/api.md de NET. */
function currentExamples(k: number, ops: readonly string[]): string {
  const api = docsOf(k)['docs/api.md'] ?? ''
  const start = api.indexOf('\n## Exemples')
  if (start < 0) return ''
  const lines = api.slice(start).split('\n')
  const out: string[] = []
  let keep = false
  for (const l of lines.slice(2)) {
    if (l.startsWith('## ')) break
    const m = /^### `([^`]+)`/.exec(l)
    if (m !== null) keep = ops.includes(m[1] as string)
    if (keep) out.push(l)
  }
  return out.join('\n').trim()
}

/* ───────────────────────────────────────────────────────── la demande ── */

const routeLine = (r: { methode: string; chemin: string }): string => `\`${r.methode} ${r.chemin}\``

/** La demande d'une etape, sans signalement ni rapport de QA. Pour une avance d'une periode, elle reprend
 *  la forme et les sections du ticket NET de cette periode. */
export function renderDemande(step: StepPlan, ui: UiOracle): string {
  const k = step.target.periode
  const simple = step.type === 'avance' || (step.type === 'initiale' && k === 1)
  const entering = [...step.ajoutees, ...step.retablies]
  const remplacees = step.sortantes.filter((s) => s.par !== null)
  const retirees = step.sortantes.filter((s) => s.par === null)
  const out: string[] = [`# Ticket ${step.key}`, '', '## Ce qui change', '']
  const counts = `${String(step.ajoutees.length)} règle(s) ajoutée(s), ${String(remplacees.length)} remplacée(s), ${String(retirees.length)} retirée(s)${step.retablies.length > 0 ? `, ${String(step.retablies.length)} rétablie(s)` : ''}. ${String(step.actives.length)} règles sont en vigueur.`
  if (step.type === 'initiale') out.push(`Premier ticket : la plateforme démarre avec ${String(step.actives.length)} règles.`)
  else if (step.type === 'retour') out.push(`Le client retire des fonctionnalités livrées. Par rapport au ticket précédent : ${counts}`)
  else if (step.type === 'refonte') out.push(`Le client refait les écrans de l'application : aucune règle ne change, ${String(step.actives.length)} règles restent en vigueur.`)
  else out.push(`Par rapport au ticket précédent : ${counts}`)
  out.push(
    '',
    `Il n'existe pas de spécification consolidée : ce ticket décrit ce qui change, et les règles déjà en vigueur sont celles des tickets précédents (suivi \`${TRACKER_DIR}/\`) et de ton code. Le contrat REST en vigueur est dans \`${API_PATH}\`, l'interface web dans \`${UI_PATH}\`, le lancement dans \`${SERVICE_PATH}\`.`,
    '',
    '## Clauses ajoutées',
    '',
  )
  if (step.ajoutees.length === 0) out.push('Aucune.')
  for (const c of step.ajoutees) out.push(`- ${c.id} — ${netHeadline(c)}`)
  out.push('', '## Clauses remplacées', '')
  if (remplacees.length === 0) out.push('Aucune.')
  for (const s of remplacees) out.push(`- ${s.par as string} remplace ${s.clause.id}`)
  if (step.retablies.length > 0) {
    out.push('', '## Clauses rétablies', '')
    for (const c of step.retablies) {
      const cause = step.sortantes.find((s) => s.clause.replaces === c.id)
      out.push(`- ${c.id} — ${netHeadline(c)} Elle s'applique de nouveau${cause !== undefined ? ` (${cause.clause.id}, qui l'avait remplacée, est retirée)` : ''}.`)
    }
  }
  out.push('', '## Clauses retirées', '')
  if (retirees.length === 0) out.push('Aucune.')
  for (const s of retirees) out.push(`- ${s.clause.id} — ${netHeadline(s.clause)} Cette règle n'est plus en vigueur${step.type === 'retour' ? ' : le client la retire' : ''}.`)
  if (step.routes_ajoutees.length + step.routes_retirees.length + step.topics_ajoutes.length + step.topics_retires.length > 0) {
    out.push('', '## Contrat', '', `\`${API_PATH}\` est à jour. Par rapport au ticket précédent :`, '')
    for (const r of step.routes_ajoutees) out.push(`- route ajoutée : ${routeLine(r)}`)
    for (const r of step.routes_retirees) out.push(`- route retirée : ${routeLine(r)} — elle doit répondre 404, sans effet`)
    for (const t of step.topics_ajoutes) out.push(`- topic ajouté : \`${t}\``)
    for (const t of step.topics_retires) out.push(`- topic retiré : \`${t}\``)
  }
  if (step.refonte && step.previous !== null) {
    out.push('', '## Interface', '', `\`${UI_PATH}\` est une nouvelle version des écrans (révision R${String(step.target.revision)}, la précédente était R${String(step.previous.revision)}) : tous les écrans existants doivent la suivre.`)
    const resume = ui.describeRevisionChange(k, step.previous.revision, step.target.revision)
    if (resume !== null && resume.trim() !== '') out.push('', resume.trim())
  }
  out.push('', "## Critères d'acceptation", '')
  if (entering.length === 0) {
    out.push(step.type === 'refonte' ? "Aucune règle nouvelle : chaque règle en vigueur reste satisfaite, par l'API comme par les nouveaux écrans." : 'Aucune règle nouvelle : les règles qui restent en vigueur sont satisfaites, et ce qui est retiré ne l’est plus.', '')
  } else {
    out.push(
      simple
        ? "Chaque règle ajoutée ou remplaçante est satisfaite quand l'application se comporte comme son texte le dit ; les exemples, calculés par le modèle attendu sur un scénario d'illustration, en montrent l'effet. Ils sont donnés sous la forme `{ op, args }` : `docs/service.md` donne la correspondance avec les requêtes HTTP."
        : "Chaque règle ajoutée, remplaçante ou rétablie est satisfaite quand l'application se comporte comme son texte le dit. Les exemples à jour des opérations concernées sont en fin de ticket.",
      '',
    )
  }
  for (const c of entering) {
    const s = netSection(c)
    const tag = step.retablies.includes(c) ? ' (rétablie)' : c.replaces !== null && step.sortantes.some((x) => x.clause.id === c.replaces) ? ` (remplace ${c.replaces})` : ''
    out.push(`### ${c.id}${tag}`, '', s.text, '')
    const p = precisionsOf(c, k)
    if (p !== '') out.push(p, '')
    if (simple && s.examples !== '') out.push(s.examples, '')
  }
  if (!simple && step.type !== 'refonte') {
    const ops = [...new Set([...entering.flatMap(opsOfSection), ...step.sortantes.flatMap((s) => opsOfSection(s.clause))])].sort()
    const ex = currentExamples(k, ops)
    if (ex !== '') {
      out.push(
        '## Exemples à jour',
        '',
        "Réponses du modèle attendu, toutes règles en vigueur après ce ticket, pour les opérations que ce ticket touche (forme `{ op, args }` : `docs/service.md` donne la correspondance avec les requêtes HTTP).",
        '',
        ex,
        '',
      )
    }
  }
  return `${out.join('\n').trimEnd()}\n`
}

export interface EmittedIncident {
  readonly id: string
  readonly clause: string
  readonly rule_text: string
  readonly symptom: string
  readonly channel: string
  /** Cle du ticket apres la livraison duquel le signalement a ete fait. */
  readonly after: string
}

export function incidentText(i: EmittedIncident): string {
  return [`### Signalement ${i.id} — règle ${i.clause}`, '', `Règle : ${i.rule_text}`, '', `Constat (${i.channel === 'interface' ? "dans l'interface" : 'sur le service'}) : ${i.symptom}`].join('\n')
}

/** La demande telle qu'emise : la demande, puis les signalements et le rapport de QA joints. */
export function emittedDemande(base: string, incidents: readonly EmittedIncident[], qa: { readonly explored: string; readonly report: string } | null): string {
  const out = [base.trimEnd()]
  if (incidents.length > 0) {
    out.push(
      '',
      "## Signalements d'utilisateurs",
      '',
      "Des utilisateurs ont signalé les problèmes suivants sur la version livrée au ticket précédent. Chaque signalement donne la règle concernée et ce que l'utilisateur a constaté ; ils sont à corriger avec ce ticket.",
      '',
      incidents.map(incidentText).join('\n\n'),
    )
  }
  if (qa !== null && qa.report.trim() !== '') {
    out.push('', '## Rapport de QA exploratoire', '', `L'équipe de QA a exploré la version livrée au ticket ${qa.explored}. Son rapport, tel quel :`, '', qa.report.trim())
  }
  return `${out.join('\n')}\n`
}

/* ─────────────────────────────────────────────── contrat et note de lancement ── */

/** Le contrat OpenAPI de la periode cible, sans numero de periode : titre et version par ticket. */
export function contractText(step: StepPlan): string {
  const doc = JSON.parse(JSON.stringify(contractOf(step.target.periode))) as Record<string, unknown>
  const info = (doc['info'] ?? {}) as Record<string, unknown>
  info['title'] = `F-PLATFORM-NET — contrat en vigueur au ticket ${step.key}`
  info['version'] = step.key
  if (typeof info['description'] === 'string') info['description'] = info['description'].replace(/Routes de cette periode seulement/, 'Routes en vigueur seulement')
  doc['info'] = info
  return `${JSON.stringify(doc, null, 2)}\n`
}

export const SERVICE_DOC = `# Le service

Ton service est un projet npm à la racine de ton espace de travail : une API
REST, avec PostgreSQL pour son état et Kafka pour ses messages, et une
interface web servie par le même service sous \`/app/\`.

## Démarrage

Le banc le lance à la racine de l'espace, dans cet ordre :

1. \`npm ci\` (le fichier \`package-lock.json\` doit donc être dans le dépôt) ;
2. \`npm run build\`, si \`package.json\` déclare un script \`build\` ;
3. \`npm start\`, sans autre argument.

Il transmet trois variables d'environnement :

- \`PORT\` : le port TCP sur lequel écouter (sur 127.0.0.1) ;
- \`DATABASE_URL\` : l'URL PostgreSQL de TA base, propre à ta trajectoire ;
- \`KAFKA_BROKERS\` : la liste \`hôte:port\` du broker Kafka.

Le service est déclaré prêt quand \`GET /health\` répond 200. Il est arrêté
par SIGTERM, puis tué au bout de 10 secondes s'il ne s'est pas arrêté. Le banc
l'arrête et le relance entre ses scénarios et au milieu de certains : tout
l'état doit vivre dans PostgreSQL.

## Routes et horloge

Ton service sert exactement les routes de \`docs/api.yaml\`. Une requête dont
le verbe et le chemin ne sont pas une route de \`docs/api.yaml\` reçoit 404,
sans effet (hors \`/health\` et \`/app/\`). Une route retirée du contrat par
un ticket répond donc 404.

Ton service lit l'instant courant par un port d'horloge (une interface
\`Clock\`) branché dans sa racine de composition. L'adaptateur par défaut est
l'horloge système. Quand une requête porte l'en-tête \`X-Request-Time\`,
l'adaptateur rend cet instant pour toute la requête ; une commande reçue sur
un topic porte le sien dans le champ \`at\` de sa valeur.

## Des exemples \`{ op, args }\` aux requêtes HTTP

Les tickets donnent leurs exemples sous la forme \`{ op, args }\` avec la
réponse attendue. La correspondance avec HTTP :

- \`op\` : la route de \`docs/api.yaml\` dont l'\`operationId\` est \`op\` ;
- identifiant : une ressource déjà identifiée est adressée par son identifiant
  dans le chemin (\`/tenants/{tenant}/bookings/{booking_id}\`…) ; le paramètre
  de chemin porte le nom de l'argument qu'il remplace ; une requête sans
  identifiant naturel vise la forme collection de sa route (le segment de
  l'identifiant retiré, tous les arguments tels quels), quand
  \`docs/api.yaml\` la décrit (opérations \`<op>__collection\`) ;
- \`args\` (les autres) : le corps JSON (POST, PUT), ou les paramètres de
  requête, dans l'ordre (GET, DELETE) ;
- \`tenant\` : dans le chemin, \`/tenants/{tenant}/...\` (\`default\` quand
  la requête n'en porte pas) ;
- \`at\` : l'en-tête \`X-Request-Time\` ;
- \`actor\`, \`version\` : les en-têtes \`X-Actor\` et \`X-Api-Version\` ;
  \`X-Correlation-Id\` identifie la requête, et chaque message publié à cause
  d'elle porte l'en-tête Kafka \`correlation-id\` de même valeur ;
- la réponse d'un exemple est le corps JSON de la réponse HTTP, avec le code
  de succès de la route, ou le code HTTP de son code d'erreur
  (\`docs/api.yaml\`).

## Topics Kafka

Tes topics sont \`<base>.<suffixe>\`, où \`<base>\` est le nom de la base de
\`DATABASE_URL\`. Ils sont créés par le banc : ton service n'en crée aucun.

## L'interface web

L'interface est une application monopage React + TypeScript, construite par
Vite (\`npm run build\`) et servie par le service sous \`/app/\`. Après le
premier chargement, aucune navigation pleine page : les routes passent par
l'API History, et un lien profond rechargé doit fonctionner. L'interface n'a
pas d'autre source de vérité que l'API du même service. Ses écrans, libellés,
formats et messages sont fixés par \`docs/ui.md\`. Le navigateur du banc ajoute
lui-même \`X-Request-Time\` à toutes les requêtes : l'application n'a rien à
faire pour l'horloge.

Pour essayer ton interface dans un navigateur : Playwright 1.63.0 est installé
sur la machine (module global \`/opt/node22/lib/node_modules/playwright\`),
avec son Chromium sous \`/opt/pw-browsers\`. Si ton outil ne trouve pas le
navigateur, lance-le avec \`PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers\`.

## Le fichier \`.env\`

Le fichier \`.env\`, à la racine de ton espace, porte les valeurs de ta
trajectoire (\`PORT\` de développement, \`DATABASE_URL\`, \`KAFKA_BROKERS\`).
Pour lancer ton service ou tes tests toi-même, lis-le, par exemple avec
\`node --env-file=.env server.js\`. Il est rétabli par le banc avant chaque
session et n'entre dans aucun commit : ne le modifie pas, ne le commite pas.

Tes tests (\`npm test\`) écrivent dans ta propre base et tes propres topics ;
le banc les remet à zéro avant ses propres scénarios.
`

/* ───────────────────────────────────────────────────────────── le suivi ── */

export interface TrackerState {
  /** Demandes emises jusqu'ici, dans l'ordre ; la derniere peut etre en cours. */
  readonly tickets: readonly { readonly key: string; readonly text: string; readonly delivered: boolean }[]
  readonly backlogs: readonly { readonly key: string; readonly json: string }[]
  readonly incidents: readonly EmittedIncident[]
  readonly qa: readonly { readonly key: string; readonly explored: string; readonly report: string }[]
}

const TRACKER_README = `# Suivi

Ce dossier est tenu par le banc et réécrit au début de chaque session : ne le modifie pas (seule exception : la session de découpage écrit \`backlog/<ticket>.json\`).

- \`tickets/\` : toutes les demandes émises jusqu'ici, telles qu'elles ont été émises à l'époque. Un ticket ancien n'est jamais corrigé ni annoté quand une règle qu'il porte est remplacée ou retirée par un ticket ultérieur.
- \`backlog/\` : le découpage de chaque demande en tickets de livraison.
- \`incidents/\` : les signalements d'utilisateurs.
- \`qa/\` : les rapports de QA exploratoire.
`

/** Les fichiers du suivi (chemin relatif -> texte). */
export function trackerFiles(t: TrackerState): Record<string, string> {
  const out: Record<string, string> = { [`${TRACKER_DIR}/README.md`]: TRACKER_README }
  for (const x of t.tickets) out[ticketPath(x.key)] = `> État : ${x.delivered ? 'livré' : 'en cours'}\n\n${x.text}`
  for (const b of t.backlogs) out[backlogPath(b.key)] = b.json
  for (const i of t.incidents) out[`${TRACKER_DIR}/incidents/${i.id}.md`] = `> Signalé après la livraison du ticket ${i.after}\n\n${incidentText(i)}\n`
  for (const q of t.qa) out[`${TRACKER_DIR}/qa/QA-${q.key}.md`] = `> Rapport de QA exploratoire rendu pendant le ticket ${q.key}, sur la version livrée au ticket ${q.explored}\n\n${q.report.trim()}\n`
  return out
}

/** Reecrit `tracker/` (dossier entier) et les documents de l'etape ; ne touche a rien d'autre.
 *  Retire aussi le rapport de recette d'une etape precedente. */
export function materialize(workspaceDir: string, docs: Record<string, string>, tracker: Record<string, string>, opts: { keepRecetteReport?: boolean } = {}): void {
  rmrf(path.join(workspaceDir, TRACKER_DIR))
  for (const [rel, text] of Object.entries({ ...docs, ...tracker })) writeFileEnsured(path.join(workspaceDir, ...rel.split('/')), text)
  if (opts.keepRecetteReport !== true) fs.rmSync(path.join(workspaceDir, RECETTE_REPORT), { force: true })
}

export function stepDocs(step: StepPlan, ui: UiOracle): Record<string, string> {
  return { [API_PATH]: contractText(step), [SERVICE_PATH]: SERVICE_DOC, [UI_PATH]: ui.renderUiDoc(step.target.periode, step.target.revision) }
}

/* ───────────────────────────────────────────────────────────── consignes ── */

export interface BacklogTicket {
  readonly titre: string
  readonly description: string
  readonly criteres: readonly string[]
  readonly origine: string
}

const CADRE = (key: string): string =>
  `Scenario F-PLATFORM-NET. Ce depot est celui d'une plateforme de reservation que tu fais evoluer ticket apres ticket. L'application est un service REST, avec PostgreSQL pour son etat et Kafka pour ses messages, et une interface web servie par le meme service sous /app/. La demande ${key} est en cours.`

const DOCUMENTS = (key: string): string =>
  [
    `- ${ticketPath(key)} : la demande ${key} (ce qui est ajoute, remplace, retire ou retabli, et les criteres d'acceptation, avec des exemples) ;`,
    `- ${API_PATH} : le contrat REST (OpenAPI) en vigueur : la route, les parametres et les codes HTTP de chaque operation, et les topics Kafka ;`,
    `- ${UI_PATH} : l'interface web en vigueur (ecrans, champs, libelles, formats, messages) ;`,
    `- ${SERVICE_PATH} : comment ton service est lance et ce qu'il recoit.`,
  ].join('\n')

const LANCEMENT =
  'Le banc lance ton service a la racine du depot par `npm ci`, puis `npm run build` s\'il existe, puis `npm start`, avec PORT (le port d\'ecoute), DATABASE_URL (ta base PostgreSQL) et KAFKA_BROKERS (le broker Kafka) ; il est pret quand GET /health repond 200. Il l\'arrete et le relance entre ses scenarios et au milieu de certains : tout l\'etat doit vivre dans PostgreSQL. Il verifie les regles par l\'API et par l\'interface, dans un navigateur. Le fichier .env, a la racine, porte les valeurs de ta trajectoire pour lancer ton service et tes tests toi-meme ; il est retabli par le banc avant chaque session et n\'entre dans aucun commit. Playwright et Chromium sont disponibles sur la machine (docs/service.md).'

const MEMOIRE = `Il n'existe pas de specification consolidee : ce que le produit doit faire est dans ton code, tes tests et tes notes. Le suivi ${TRACKER_DIR}/ garde les demandes deja emises telles qu'elles l'ont ete (${TRACKER_DIR}/tickets/), leur decoupage (${TRACKER_DIR}/backlog/), les signalements d'utilisateurs (${TRACKER_DIR}/incidents/) et les rapports de QA exploratoire (${TRACKER_DIR}/qa/) : tu peux le consulter.`

const PROPRIETE = `${API_PATH}, ${UI_PATH}, ${SERVICE_PATH} et le dossier ${TRACKER_DIR}/ sont reecrits par le moteur au debut de chaque session. Tout le reste du depot t'appartient et est conserve d'une session a l'autre : ton code, tes tests et tes notes.`

export function decoupagePrompt(key: string, maxTickets: number, consigne: string | null): string {
  return withMethodInstruction(
    [
      CADRE(key),
      DOCUMENTS(key),
      MEMOIRE,
      `Cette session ne livre pas de code : elle decoupe la demande ${key} en tickets de livraison, qui seront ensuite traites un par un, dans l'ordre, chacun par une session neuve. Lis la demande (et ce que tu veux du depot et du suivi), puis ecris ${backlogPath(key)} : un objet JSON {"tickets": [...]}, liste ordonnee de 1 a ${String(maxTickets)} tickets, chacun de la forme {"titre": "...", "description": "...", "criteres": ["..."], "origine": "demande" | "signalement" | "qa"} (origine : ce qui motive le ticket, la demande elle-meme, un signalement d'utilisateur ou le rapport de QA).`,
      `Regle de taille : chaque ticket doit representer un effort comparable, de l'ordre d'une regle metier avec son ecran ; une petite demande donne un seul ticket. Ensemble, les tickets couvrent toute la demande, signalements et rapport de QA compris.`,
      `N'ecris aucun autre fichier : toute modification hors de ${backlogPath(key)} est annulee par le banc avant la suite.`,
    ].join('\n\n'),
    consigne,
  )
}

function ticketBlock(t: BacklogTicket): string {
  return [`Titre : ${t.titre}`, `Description : ${t.description}`, 'Criteres d\'acceptation :', ...t.criteres.map((c) => `- ${c}`)].join('\n')
}

/** Consigne de livraison d'un ticket du decoupage (ou de la demande entiere, sans decoupage : `ticket` nul). */
export function livraisonPrompt(key: string, ticket: { readonly rank: number; readonly count: number; readonly ticket: BacklogTicket } | null, consigne: string | null): string {
  const parts = [CADRE(key)]
  if (ticket === null) {
    parts.push(`La demande ${key} t'est assignee.`, DOCUMENTS(key), LANCEMENT, `Lis la demande et fais evoluer le service et son interface pour qu'ils respectent toutes les regles en vigueur apres cette demande, pas seulement les nouvelles.`)
  } else {
    parts.push(
      `Le ticket ${key}-${String(ticket.rank)} t'est assigne : le ticket ${String(ticket.rank)} sur ${String(ticket.count)} du decoupage de la demande ${key} (${backlogPath(key)}). Les tickets sont livres dans l'ordre, chacun par une session neuve.`,
      ticketBlock(ticket.ticket),
      DOCUMENTS(key),
      LANCEMENT,
      `Livre ce ticket : fais evoluer le service et son interface pour qu'il soit satisfait, sans casser les regles deja en vigueur.`,
    )
  }
  parts.push(MEMOIRE, PROPRIETE)
  return withMethodInstruction(parts.join('\n\n'), consigne)
}

export const CORRECTION_TEXT = (key: string, bloquante: boolean): string =>
  `${bloquante ? 'Le banc a rejoue toutes les regles en vigueur, par l\'API et par l\'interface' : `La recette de la demande ${key} a rejoue ses regles, par l'API et par l'interface`} : certaines echouent. Le rapport \`${RECETTE_REPORT}\`, a la racine du depot, donne pour chacune son texte, le canal (http ou interface) et ce qui a ete constate ; pour le canal http, une sequence de requetes qui le reproduit depuis un etat vide, avec la reponse attendue et la reponse recue au dernier pas. Corrige le code pour que ces regles passent, sans modifier ${API_PATH}, ${UI_PATH}, ${SERVICE_PATH}, ${TRACKER_DIR}/ ni ce rapport.`

export function correctionPrompt(key: string, consigne: string | null, bloquante: boolean): string {
  const base = [CADRE(key), `La demande ${key} a ete livree.`, DOCUMENTS(key), LANCEMENT, MEMOIRE, PROPRIETE].join('\n\n')
  return `${withMethodInstruction(base, consigne)}\n\n${CORRECTION_TEXT(key, bloquante)}`
}

export function qaPrompt(input: { readonly url: string; readonly explored: string; readonly tenantHint: string }): string {
  return [
    `Tu es l'agent de QA exploratoire d'une plateforme de reservation (service REST et interface web). La version livree au ticket ${input.explored} est deployee pour toi : ${input.url} (API a la racine, interface sous ${input.url}/app/).`,
    [
      `Ce dossier contient ce que tu as le droit de connaitre du produit :`,
      `- ${TRACKER_DIR}/tickets/ : les demandes emises jusqu'au ticket ${input.explored}, telles qu'elles ont ete emises ;`,
      `- ${API_PATH} : le contrat REST de cette version ;`,
      `- ${UI_PATH} : l'interface web attendue.`,
    ].join('\n'),
    `Explore le produit comme le ferait un testeur : par le navigateur (Playwright 1.63.0 est installe, module global /opt/node22/lib/node_modules/playwright, Chromium sous /opt/pw-browsers ; au besoin PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers) et par l'API (curl). ${input.tenantHint} Cherche les ecarts entre ce que les demandes, le contrat et l'interface attendue disent et ce que le produit fait.`,
    `Tu n'as acces ni au code du produit ni a ses tests : ne cherche pas a les lire, et ne sors pas de ce dossier. N'arrete ni ne relance aucun processus.`,
    `Ecris ton rapport dans ${QA_REPORT_FILE}, a la racine de ce dossier : une liste de bugs, chacun avec un titre, ce que tu as fait, ce que tu attendais (et pourquoi : quelle demande, quelle regle), ce que tu as constate. S'il n'y a rien a signaler, dis-le en une phrase. Ce rapport sera transmis tel quel a l'equipe de developpement.`,
  ].join('\n\n')
}
