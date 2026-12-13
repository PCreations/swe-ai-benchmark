import type { BackOfficeAffiliations } from './back-office-affiliations'
import type { BackOfficeAssociation } from './back-office-association'
import type { BackOfficeOrganizations } from './back-office-organizations'
import type { BackOfficePractitioners } from './back-office-practitioners'
import type { BackOfficeStructures } from './back-office-structures'
import type { BackOfficeTrials } from './back-office-trials'
import type { BackOfficeTrialPrograms } from './back-office-trial-programs'
import type { Confirmation, LeaveChoice, LeaveMeans, LeavePrompt, Refusal } from './common'

/** Where the back-office user currently is. */
export interface BackOfficeLocation {
  page: 'organizations list' | 'organization' | 'structure' | 'deployed trial' | 'practitioners list' | 'practitioner' | 'other'
  /** Name of the organization whose page (or structure, or deployed trial) is open, else null. */
  organization: string | null
  /** Name of the open structure, else null. */
  structure: string | null
  /** Name of the open deployed trial, else null. */
  trial: string | null
  /** Login email of the practitioner whose profile is open, else null. */
  practitioner: string | null
  /** Section or view open on that page (e.g. "General", "Structures", "Associated trials", "Members"), else null. */
  section: string | null
}

/** The back-office application (no sign-in: whoever reaches it is a back-office user). */
export interface BackOffice
  extends BackOfficeOrganizations,
    BackOfficeStructures,
    BackOfficePractitioners,
    BackOfficeAffiliations,
    BackOfficeAssociation,
    BackOfficeTrials,
    BackOfficeTrialPrograms {
  /** Where the user currently is. */
  location(): Promise<BackOfficeLocation>
  /** Reloads the current page; when an unsaved-changes prompt appears, discards the changes. */
  reload(): Promise<void>
  /** Tries to leave the open section, page or flow by the given means (the driver picks the destination); reports whether an unsaved-changes prompt appeared. */
  leave(means: LeaveMeans): Promise<LeavePrompt>
  /** Answers the unsaved-changes prompt currently shown. */
  answerLeavePrompt(choice: LeaveChoice): Promise<void>
  /** Reads the confirmation step currently shown, or null when none. */
  confirmation(): Promise<Confirmation | null>
  /** Confirms the confirmation step currently shown; returns an error message shown, or null. */
  confirm(): Promise<Refusal>
  /** Abandons (cancels) the confirmation step currently shown. */
  abandon(): Promise<void>
  /** The latest success or confirmation message shown (toast, banner), verbatim, or null when none is shown. */
  notice(): Promise<string | null>
}
