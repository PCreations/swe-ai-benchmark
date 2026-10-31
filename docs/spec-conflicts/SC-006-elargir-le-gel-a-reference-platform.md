# SC-006 — Élargir le gel à une troisième racine, `acceptance/reference-platform`

    statut : RESOLU — par l'ADR-021, accepté par le mandant (commit 5a23e26,
             « ADR-021 accepte : chantier F-PLATFORM, taches T70 a T77 au
             registre »), qui prévoit des faits « calculés à la main et gelés
             dans la racine `acceptance/reference-platform` » (T70 à T72)
    ouvert : 31/10/2026
    porte  : docs/FROZEN_ROOTS.json

## Pourquoi un SPEC_CONFLICT

`docs/FROZEN_ROOTS.json` dit : « Le modifier après le gel exige un
SPEC_CONFLICT ouvert : il invalide les 44 attestations. » Ce document est
cette trace, sur le modèle de SC-005.

## Ce qui change

La déclaration **élargit** le périmètre gelé ; elle ne retire rien :

- `acceptance/reference` et `acceptance/reference-long` sont inchangées,
  octet pour octet, et gardent leur oid ;
- `acceptance/reference-platform` est déjà en zone REFERENCE de
  `verification/ownership.json` (seul le rôle fixture-transcriber l'écrit) ;
  elle est désormais déclarée dans `docs/FROZEN_ROOTS.json` avec l'oid constaté
  au dernier commit qui l'a modifiée (8201da3), c'est-à-dire après application
  des décisions du mandant du 31/10/2026 (Q66, Q67, Q68).

## Effet

Toutes les attestations sont re-périmées par le changement de
`docs/FROZEN_ROOTS.json` ; elles sont re-prouvées par `bench accept`, comme
après tout changement de registre. Toute modification ultérieure de
`acceptance/reference-platform` exige un nouveau SPEC_CONFLICT.
