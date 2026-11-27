/**
 * T81 (ADR-023 décision 1) — tampon de sortie des lectures `psql` du pilote.
 *
 * `execFileSync` plafonne par défaut sa sortie à 1 Mio : au-delà, la lecture
 * échoue (ENOBUFS). Les sessions persistées d'une campagne ordinaire (480
 * sessions F-PLATFORM, ~2 Mio de sorties brutes) dépassent ce plafond, et le
 * rapport final n'était pas produit. Toutes les lectures `psql` de ce paquet
 * passent donc ce tampon, dimensionné à la limite pratique d'une chaîne V8
 * plutôt qu'à une taille de campagne supposée.
 */
export const PSQL_MAX_BUFFER = 512 * 1024 * 1024
