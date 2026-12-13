import type { Refusal } from './common'
import type { InvitationInput } from './practitioner-patient-record'

/** Practitioner-app verbs about the free-text search of the patients view (T051). */
export interface PractitionerPatientSearch {
  /** Types `query` in the "Search a patient" field of the open patients view, replacing its content, without submitting it (no Enter, no search button). */
  typePatientSearch(query: string): Promise<void>
}

/** Practitioner-side requests about a patient's account (T053). */
export interface PractitionerPatientAccount {
  /**
   * Sends the system, bypassing the screens, with this browser's practitioner session, an invitation send for the patient whose clinical
   * trial identifier is `trialIdentifier`, with these values and channels (the send the invitation step would make); returns the rejection
   * error, or null when accepted.
   */
  requestPatientInvitation(trialIdentifier: string, values: InvitationInput, channels: ('e-mail' | 'SMS')[]): Promise<Refusal>
}
