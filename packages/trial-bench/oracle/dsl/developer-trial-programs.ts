import type { Refusal } from './common'

/** The operation associating Program Templates with a catalog trial (T078): reserved to back-office users, with no screen. */
export interface DeveloperTrialPrograms {
  /**
   * Associates the Program Templates named `templates` (library names) with the whole catalog trial named `trial` through that
   * operation, in one call; returns the rejection it reports (verbatim), or null when the association went through.
   */
  associateProgramTemplates(trial: string, templates: string[]): Promise<Refusal>
  /** The names of the Program Templates the catalog trial references, as the library names them now, one entry per reference held. */
  trialProgramTemplates(trial: string): Promise<string[]>
}
