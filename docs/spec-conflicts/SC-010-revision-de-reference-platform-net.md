# SC-010 — Réviser la racine gelée `acceptance/reference-platform-net`

    statut : RESOLU — par décision du mandant le 14/11/2026 (identifiants dans
             le chemin ; « horloge seule » via un port d'horloge de la racine de
             composition), inscrite à l'historique de l'ADR-027
    ouvert : 14/11/2026
    porte  : docs/FROZEN_ROOTS.json, racine acceptance/reference-platform-net

## Pourquoi un SPEC_CONFLICT

La racine a été gelée par SC-008. La modifier exige ce document. Aucune
campagne n'a encore été conduite sur F-PLATFORM-NET : aucun résultat ne dépend
de l'ancienne racine.

## Ce qui change

- Identifiants dans le chemin (`/tenants/{tenant}/bookings/{booking_id}`…) ;
  une requête sans l'identifiant attendu vise la forme collection de sa route
  (même route, identifiant omis), ce qui préserve la bijection opération ↔ route.
- `X-Bench-Period` disparaît ; `X-Bench-At` devient `X-Request-Time`,
  facultatif. Une route absente du contrat de la période répond 404.
- Commandes sur topic : `{ at, tenant, actor?, version?, args }`, sans période.
- Mêmes 776 étapes et 543 faits, dérivés des seules racines gelées F-PLATFORM
  (inchangées), par `acceptance/fixtures/platform-net/generer-reference.mjs`
  révisé (commit 6c367703), qui reproduit la racine octet pour octet.

La racine régénérée est au commit 42e47e07 (rôle fixture-transcriber). Les quatre
autres racines gelées sont inchangées.

## Effet

Toutes les attestations sont re-périmées ; T92, T93 et T94 sont ré-implémentées
puis re-prouvées. Toute modification ultérieure exige un nouveau SPEC_CONFLICT.
