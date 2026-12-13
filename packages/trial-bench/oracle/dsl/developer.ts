import type { CatalogStatus, DataRegime } from './common'
import type { DeveloperLibrary } from './developer-library'
import type { DeveloperTrialPrograms } from './developer-trial-programs'
import type { DeveloperScoring } from './developer-scoring'
import type { DeveloperSignalRules } from './developer-signal-rules'
import type { DeveloperSignalCatalogue } from './developer-signal-catalogue'

/** A catalog trial (protocol) as provisioned by the developer operation. */
export interface CatalogTrial {
  /** Unique across the catalog. */
  name: string
  therapeuticArea: string
  dataRegime: DataRegime
  /** Control arm names, in protocol order (possibly none). */
  controlArms: string[]
  status: CatalogStatus
}

/** Developer operations: data provisioned without a screen (seeds, documented commands). */
export interface Developer extends DeveloperLibrary, DeveloperTrialPrograms, DeveloperScoring, DeveloperSignalRules, DeveloperSignalCatalogue {
  /** Provisions a catalog trial through the catalog-trial developer operation (creates it, or updates the one with this name). */
  provisionCatalogTrial(trial: CatalogTrial): Promise<void>
  /** Changes the catalog status of an existing catalog trial through the developer operation. */
  setCatalogTrialStatus(name: string, status: CatalogStatus): Promise<void>
  /** Reads a catalog trial as the catalog holds it, or null when absent (the seed provides AURORA-2 and BOREAL-1). */
  catalogTrial(name: string): Promise<CatalogTrial | null>
  /** Arms a pending terms of service and privacy policy consent on the practitioner account with this login email (developer operation of T025). */
  armPendingConsent(email: string): Promise<void>
  /** Adds a therapeutic area to the offered list with this short label and rank, without a release. */
  addTherapeuticArea(area: { label: string; rank: number }): Promise<void>
  /** The therapeutic areas offered, with their short label and rank, ordered by rank. */
  therapeuticAreas(): Promise<{ label: string; rank: number }[]>
}
