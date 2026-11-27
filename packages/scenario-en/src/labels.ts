// English wording of the section titles and set phrases that the French templates inject around the clause text
// (packages/scenario/src/f-platform-docs.ts: ticket and specification), plus the phrases a request needs for the
// cases the French ticket never had (jumps, rollbacks, restored rules, contract differences).
//
// French original in the comment after each entry, when there is one.
export const LABELS_EN = {
  requestTitle: (key: string): string => `# Request ${key}`, // « # Ticket Pnn — F-PLATFORM, période n sur 24 »
  whatChanges: '## What changes', // « ## Ce qui change »
  rulesAdded: '## Rules added', // « ## Clauses ajoutées »
  rulesReplaced: '## Rules replaced', // « ## Clauses remplacées »
  rulesRestored: '## Rules restored',
  rulesRemoved: '## Rules removed', // « ## Clauses retirées »
  contract: '## Contract',
  acceptanceCriteria: '## Acceptance criteria', // « ## Critères d'acceptation »
  upToDateExamples: '## Up-to-date examples',
  none: 'None.', // « Aucune. »
  examples: 'Examples:', // « Exemples : »
  clarifications: 'Clarifications:', // « Précisions : »
  replaces: (by: string, replaced: string): string => `${by} replaces ${replaced}`, // « X remplace Y »
  replacesTag: (replaced: readonly string[]): string => ` (replaces ${replaced.join(', ')})`, // « (remplace Y) »
  restoredTag: ' (restored)',
  firstRequest: (active: number): string => `This is our first request: the platform starts with ${String(active)} rules.`, // « Première période : la plateforme démarre avec N règles. »
  counts: (added: number, replaced: number, removed: number, restored: number, active: number): string =>
    `${String(added)} rule(s) added, ${String(replaced)} replaced, ${String(removed)} removed${restored > 0 ? `, ${String(restored)} restored` : ''}. ${String(active)} rules are in force.`, // « n règle(s) ajoutée(s), n remplacée(s), n retirée(s). N règles sont en vigueur. »
  comparedWithPrevious: 'Compared with our previous request: ', // « Par rapport à la période Pn : »
  rollbackLead: 'We are withdrawing features that were delivered. ',
  nothingChanges: (active: number): string => `No rule changes: the ${String(active)} rules in force remain the same.`,
  whereThingsAre: (p: { tracker: string; api: string; ui: string; service: string }): string =>
    `There is no consolidated specification: this request describes what changes, and the rules already in force are those of our earlier requests (\`${p.tracker}\`) and of your code. The REST contract in force is in \`${p.api}\`, the web interface in \`${p.ui}\`, how the service is launched in \`${p.service}\`.`, // « La spécification à jour est dans docs/spec.md, le contrat d'interface dans docs/api.md. Ce ticket décrit ce qui change ; … »
  removedLine: (id: string, restored: string | null, headline: string): string =>
    `- ${id} is no longer in force${restored !== null ? ` (${restored} applies again)` : ', with no replacement'} — ${headline}`, // « Pn.Rk n'est plus en vigueur à partir de Pn, sans remplaçante. »
  restoredLine: (id: string, cause: string | null, headline: string): string =>
    `- ${id} applies again${cause !== null ? ` (${cause}, which had replaced it, is withdrawn)` : ''} — ${headline}`,
  contractLead: (api: string): string => `\`${api}\` is up to date. Compared with our previous request:`,
  routeAdded: (route: string): string => `- route added: \`${route}\``,
  routeRemoved: (route: string): string => `- route removed: \`${route}\` — it must answer 404, with no effect`,
  topicAdded: (topic: string): string => `- topic added: \`${topic}\``,
  topicRemoved: (topic: string): string => `- topic removed: \`${topic}\``,
  noNewRule: 'No new rule: the rules that remain in force are satisfied, and what is withdrawn no longer is.', // « Aucune règle nouvelle : les règles en vigueur restent celles de la période précédente. »
  criteriaWithClauseExamples: (service: string): string =>
    `Each added or replacing rule is satisfied when the application behaves as its text says; the examples, computed by the reference model on an illustration scenario, show its effect. They are given in the form \`{ op, args }\`: \`${service}\` explains how that form maps to HTTP requests.`, // « Chaque règle ajoutée ou remplaçante est satisfaite quand l'application se comporte comme son texte le dit ; les exemples, calculés par le modèle attendu sur le scénario d'illustration de docs/api.md, en montrent l'effet. »
  criteriaWithCurrentExamples: 'Each added, replacing or restored rule is satisfied when the application behaves as its text says. Up-to-date examples of the operations concerned are at the end of this request.',
  currentExamplesLead: (service: string): string =>
    `Responses of the reference model, with all the rules in force after this request, for the operations this request touches (form \`{ op, args }\`: \`${service}\` explains how that form maps to HTTP requests).`,
} as const
