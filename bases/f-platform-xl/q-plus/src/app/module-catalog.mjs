/**
 * Modules de fond déclarés par l'application et leurs dépendances
 * (CONCEPTION-FOND §4) : l'ordre de chargement respecte les dépendances.
 */

/** Modules de fond, avec les modules dont chacun dépend. */
export const BACKGROUND_MODULES = Object.freeze([
  { id: 'inventory', dependsOn: [] },
  { id: 'imports', dependsOn: ['inventory'] },
  { id: 'support', dependsOn: [] },
  { id: 'notifications', dependsOn: [] },
  { id: 'ledger', dependsOn: [] },
  { id: 'audit', dependsOn: [] },
  { id: 'staff', dependsOn: [] },
  { id: 'settings', dependsOn: [] },
  { id: 'crm', dependsOn: [] },
  { id: 'reports', dependsOn: ['inventory', 'support', 'staff', 'ledger'] },
])

/**
 * Dépendances déclarées d'un module (vide s'il n'est pas déclaré).
 * @param {string} id
 * @returns {string[]}
 */
export function declaredDependencies(id) {
  return BACKGROUND_MODULES.find((entry) => entry.id === id)?.dependsOn ?? []
}

/**
 * Rang de déclaration d'un module (les modules non déclarés viennent après).
 * @param {string} id
 */
function declarationRank(id) {
  const index = BACKGROUND_MODULES.findIndex((entry) => entry.id === id)
  return index < 0 ? BACKGROUND_MODULES.length : index
}

/**
 * Ordonne des modules enregistrés pour que chacun suive ses dépendances
 * présentes ; à défaut de contrainte, l'ordre de déclaration est gardé.
 * @template {{ id: string }} T
 * @param {T[]} registrations
 * @returns {T[]}
 */
export function orderByDependencies(registrations) {
  const pending = [...registrations].sort((left, right) => declarationRank(left.id) - declarationRank(right.id))
  const ordered = []
  const isLoaded = (id) => ordered.some((entry) => entry.id === id)
  const isPresent = (id) => registrations.some((entry) => entry.id === id)
  const isReady = (entry) => declaredDependencies(entry.id).every((dep) => !isPresent(dep) || isLoaded(dep))
  while (pending.length > 0) {
    const index = pending.findIndex(isReady)
    if (index < 0) throw new Error(`dependency cycle among modules: ${pending.map((entry) => entry.id).join(', ')}`)
    ordered.push(pending.splice(index, 1)[0])
  }
  return ordered
}
