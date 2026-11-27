# SC-011 — `--allowedTools` restreint-il les outils que voit le candidat ?

    statut : RESOLU — durcissement décidé par l'orchestrateur le 15/11/2026,
             avant le passage de variance (les passages préalables n'entrent
             pas dans l'analyse)
    ouvert : 15/11/2026
    porte  : packages/agents/src/index.ts (argv), packages/activities/src/token-ledger.ts
             (grand livre), acceptance/T90.spec.ts (A3), acceptance/T91.spec.ts (A3)

## Les faits

Passage court F-PLATFORM-NET, bras T, période P20, session `54d07a5f`
(claude 2.1.323, `--permission-mode dontAsk --allowedTools
Read,Grep,Glob,Edit,Write,Bash,Task`).

- L'événement `system/init` du flux annonce 27 outils : Task, Bash,
  CronCreate, CronDelete, CronList, DesignSync, Edit, EnterWorktree,
  ExitWorktree, Glob, Grep, ListAgents, Monitor, NotebookEdit,
  PushNotification, Read, RemoteTrigger, ReportFindings, ScheduleWakeup,
  SendMessage, Skill, TaskStop, ToolSearch, WebFetch, WebSearch, Workflow,
  Write. `--allowedTools` **pré-autorise** une liste ; il ne **restreint
  pas** l'ensemble des outils exposés. C'est `--tools <liste>` qui le fait.
- La CLI a bloqué un `sleep 60` chaîné en suggérant `Monitor`. Le candidat a
  appelé `Monitor` ; l'appel a échoué en `InputValidationError` (schéma non
  chargé) et n'a **rien exécuté**. Le grand livre a classé la session
  `outil_inconnu` (II.5) et la période a échoué.
- Sur les 22 sessions de P1 à P20, **aucun outil hors liste n'a été
  exécuté** : 178 appels Bash, 12 Read, 2 `bash` rejetés par la CLI (II.6).
  L'écart porte donc sur l'**exposition** (schémas d'outils supplémentaires
  dans le contexte, donc des jetons), identique dans les trois bras, mais
  contraire au pré-enregistrement (« Outils identiques dans les trois bras :
  Read, Grep, Glob, Edit, Write, Bash et Task »).

## Décision

1. **Argv.** Toute session du candidat (tous bras, livraison et correction)
   porte `--tools` **exactement une fois**, avec **exactement la même
   valeur** (même chaîne) que `--allowedTools`. Rien d'autre ne change.
2. **T90.A3.** La comparaison à l'argv « sans T90 » admet cette seule
   différence en plus de l'ajout de `Task` (T91) : une occurrence de
   `--tools` suivie de la valeur de `--allowedTools` de la même session est
   retirée avant comparaison. Un second `--tools`, une valeur différente, ou
   un `--tools` sans valeur reste un écart.
3. **Grand livre (II.5).** Une session dont un événement `system/init`
   annonce dans `tools` un nom hors {Read, Grep, Glob, Edit, Write, Bash,
   Task} échoue avec un **nouveau code nommé `outils_exposes`**, distinct des
   trois autres : données brutes conservées dans
   `bench_token_ledger_sessions`, aucune ligne dans les trois autres tables,
   période en échec. L'init des sept outils reste accepté.

## Pourquoi ce n'est pas un affaiblissement

Les cas existants ne perdent aucune exigence : T91.A3 exige en plus le
drapeau `--tools`, T90 exige en plus un quatrième échec nommé, et la seule
tolérance ajoutée à T90.A3 est **liée** (la valeur doit être celle de
`--allowedTools` de la même session, une fois). Un banc qui n'ajoute pas
`--tools`, ou qui expose un outil de plus, rougit.

## Conséquence pour l'expérience

Le passage court a tourné de P1 à P19 avec l'exposition large ; il n'entre
pas dans l'analyse, et la déviation est rapportée. Le passage de variance et
l'expérience tournent avec `--tools`.
