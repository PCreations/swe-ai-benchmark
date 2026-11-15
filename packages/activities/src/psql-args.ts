/**
 * Arguments de `psql` pour une requete donnee.
 *
 * Une requete passee par `-c` est un argument de processus : au-dela de la
 * taille maximale d'un argument (128 Kio par chaine sous Linux), `spawn`
 * echoue en E2BIG avant meme de lancer psql. C'est le cas des sorties
 * stream-json reelles conservees par le grand livre (T90), de plusieurs Mio.
 *
 * Au-dessus du seuil, la requete passe par l'entree standard (`-f -`), dans
 * une transaction unique (`-1`), comme `-c` l'execute pour plusieurs
 * instructions. En dessous, rien ne change.
 */
export const PSQL_INLINE_MAX_BYTES = 64 * 1024

const tooLong = (sql: string): boolean => Buffer.byteLength(sql, 'utf8') > PSQL_INLINE_MAX_BYTES

export function psqlArgsFor(base: string[], sql: string): string[] {
  return tooLong(sql) ? [...base, '-1', '-f', '-'] : [...base, '-c', sql]
}

export function psqlInputFor(sql: string): string | undefined {
  return tooLong(sql) ? sql : undefined
}
