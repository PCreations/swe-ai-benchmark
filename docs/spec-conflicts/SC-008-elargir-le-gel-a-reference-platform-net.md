# SC-008 — Élargir le gel à une cinquième racine, `acceptance/reference-platform-net`

    statut : RESOLU — par l'ADR-027, accepté par le mandant le 13/11/2026
             (« J'accepte l'ADR-027 »), qui prévoit la racine
             `acceptance/reference-platform-net/` (T92)
    ouvert : 13/11/2026
    porte  : docs/FROZEN_ROOTS.json

## Pourquoi un SPEC_CONFLICT

`docs/FROZEN_ROOTS.json` dit : « Le modifier après le gel exige un
SPEC_CONFLICT ouvert : il invalide les attestations. » Ce document est cette
trace, sur le modèle de SC-005 à SC-007.

## Ce qui change

La déclaration **élargit** le périmètre gelé ; elle ne retire rien :

- les quatre racines déjà gelées sont inchangées, octet pour octet, et gardent
  leur oid ;
- `acceptance/reference-platform-net` est en zone REFERENCE de
  `verification/ownership.json` (commit 13d9fce5) ; elle est déclarée avec
  l'oid constaté au commit qui l'a produite (402e9334) : 51 fichiers — contrat
  OpenAPI de chaque période, correspondance bijective opération ↔ route
  (37/37), 6 topics, 776 étapes de rejeu et 543 faits, dérivés mécaniquement
  des seules racines gelées F-PLATFORM par
  `acceptance/fixtures/platform-net/generer-reference.mjs` (relancé et comparé
  octet pour octet par les préconditions de T92).

## Effet

Toutes les attestations sont re-périmées par le changement de
`docs/FROZEN_ROOTS.json` ; elles sont re-prouvées par `bench accept`. Toute
modification ultérieure de `acceptance/reference-platform-net` exige un
nouveau SPEC_CONFLICT.
