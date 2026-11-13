# SC-009 — Un trailer `Bench-Role` mal orthographié rend-il une plage entière impropre ?

    statut : RESOLU — option « erratum tracé », arbitrée par le mandant le 13/11/2026
    ouvert : 13/11/2026
    porte  : verification/runner/accept.mjs (twoKeyAudit), verification/role-errata.json

## Les faits

Le commit `ecb8c8363122` (« registre : inscrire T92-T95 ») porte
`Bench-Role: spec`, qui n'est pas un rôle déclaré dans
`verification/ownership.json`. Le rôle voulu était `spec-extractor`. Les deux
fichiers touchés (`verification/tasks.extensions.json`,
`verification/cases.extensions.lock.json`) sont en zone REGISTRY, que
`spec-extractor` écrit : `guard-paths.mjs spec-extractor` les accepte.

`bench accept` re-dérive la partition sur la plage (porte rouge .. HEAD]. Toute
tâche dont la porte rouge précède ce commit (T00 à T89) est donc refusée
`PROOF_TAINTED`, et leur rouge ne peut plus être réenregistré puisqu'elles sont
implémentées.

## Options

- **A — erratum tracé (retenue).** Un fichier `verification/role-errata.json`,
  en zone REGISTRY, relit ce commit précis sous `spec-extractor`.
- B — réécrire l'historique : tous les sha changent, les portes rouges de T90 à
  T95 deviennent inutilisables et ne peuvent pas être réenregistrées.
- C — laisser en l'état : T00 à T89 ne seraient plus jamais prouvées à HEAD.

## Ce que l'erratum permet, et ce qu'il interdit

Une entrée ne s'applique que si :

1. le commit est nommé par son **sha complet** ;
2. son trailer est **exactement** `trailer_lu` ;
3. `trailer_lu` **n'est pas** un rôle déclaré — un rôle valide n'est jamais
   réinterprété, la règle des deux clés ne peut donc pas être contournée ;
4. `role_corrige` est un rôle déclaré.

Les fichiers du commit restent contrôlés par `guard-paths` contre le rôle
corrigé, et l'audit de la plage le signale par une ligne `ERRATUM`. Toute
nouvelle entrée exige un nouveau SPEC_CONFLICT.

## Effet

Toutes les attestations sont re-périmées (changement du vérificateur et du
registre) et sont re-prouvées par `bench accept`.
