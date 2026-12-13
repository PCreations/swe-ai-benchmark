import type { Refusal } from './common'

/*
 * Practitioner-app verbs about a monitored patient's review status (T122-T127): reading it on a row of the Signals list (T115) and in the
 * banner of the patient record (T044), with who set it and since when (T124), and setting it from either place. A view is loaded when it
 * is opened (the Signals list through `openSignalsList`, a record through `openPatient` or `openPatientFromSignalsList`): the verbs below
 * act on the view as it was loaded and never reload, refresh or reopen it, before or after their gesture; what a view gives only on demand
 * (hover, tooltip, popover, expanded detail) is revealed and closed again by the driver. Every verb waits until the view has settled.
 */

/** A review status, as the product names it: NEED_REVIEW ("To review"), FOLLOWING ("Following"), UP_TO_DATE ("Up to date"). */
export type ReviewStatus = 'NEED_REVIEW' | 'FOLLOWING' | 'UP_TO_DATE'

/** A review status as shown. */
export interface ReviewStatusView {
  /** The status it stands for, normalised from its label (or its badge's accessible name); 'other' when it stands for none of the three. */
  status: ReviewStatus | 'other'
  /** The status's label it reads, at a glance or, when the glance shows none (a colour, an icon), on demand, verbatim (e.g. "To review"). */
  label: string
  /** Everything the status itself gives on demand (its detail opened, then closed), verbatim, whatever it holds; null when it gives nothing. */
  onDemand: string | null
}

/** The review status of a row of the Signals list, with the two properties T124 adds to the rows. */
export interface SignalsListReview {
  /** The review status the row shows, or null when it shows none. */
  review: ReviewStatusView | null
  /** What the "who set the status" property of the row reads at a glance, verbatim; null when the property is not displayed or reads nothing. */
  setBy: string | null
  /** The "time in status" property of the row; null when the property is not displayed or reads nothing. */
  timeInStatus: {
    /** What it reads at a glance, verbatim (e.g. "12 min"). */
    text: string
    /** The state it conveys (colour, icon, badge or accessible name), normalised: "watch", "late", or "none" when it conveys neither. */
    state: 'none' | 'watch' | 'late'
    /** What the time itself gives on demand (opened, then closed), verbatim; null when it gives nothing. */
    onDemand: string | null
  } | null
}

/** What happened when a review status was chosen. */
export interface ReviewGesture {
  /** The message shown when the gesture was refused, verbatim; null when it was not refused (applied, or nothing to change). */
  refusal: Refusal
  /** Whether the app invites to reload the view (an action to reload it, or a message asking to), at the gesture or right after it. */
  reloadInvited: boolean
  /**
   * Whether anything was asked between choosing the status and its being taken into account: a confirmation, or a text to write. When
   * something is asked, the driver confirms, leaving any text empty, so that the gesture goes on.
   */
  asked: boolean
}

/** The one highlight the banner of a patient record carries where the account status stands (T049, T122). */
export interface BannerHighlight {
  /** What stands there: the account status control (T049), the review status (T122), or nothing at all. */
  kind: 'account status' | 'review status' | 'nothing'
  /** What it reads at a glance, verbatim; '' when nothing stands there. */
  text: string
}

/** Practitioner-app verbs about the review status. */
export interface PractitionerReviewStatus {
  /**
   * In the open Signals list as it was loaded, reads the review status and the "who set the status" and "time in status" properties of
   * the row showing the identifier `identifier` exactly (scrolling the list to its row when needed); null when no row shows it.
   */
  signalsListReview(identifier: string): Promise<SignalsListReview | null>
  /**
   * In the open Signals list as it was loaded, chooses `status` for the patient whose row shows the identifier `identifier`, through that
   * row's review status control (its choice opened, the status picked), scrolling the list to its row when needed; `status` may be the
   * one already set.
   */
  setReviewStatusFromSignalsList(identifier: string, status: ReviewStatus): Promise<ReviewGesture>
  /** What the banner of the open patient record carries where the account status stands. */
  recordBannerHighlight(): Promise<BannerHighlight>
  /** The review status the open patient record shows (in its banner), or null when it shows none. */
  recordReviewStatus(): Promise<ReviewStatusView | null>
  /** On the open patient record as it was loaded, chooses `status` through the review status control of its banner. */
  setReviewStatusFromRecord(status: ReviewStatus): Promise<ReviewGesture>
}

/** Practitioner-app verbs about arriving from a link of an e-mail (T126). */
export interface PractitionerLinkArrival {
  /**
   * On the sign-in entry this browser shows at the moment (for example after following a link while signed out), types these credentials
   * and submits them, without opening the sign-in entry anew; returns the refusal message shown, or null when authenticated.
   */
  signInHere(email: string, password: string): Promise<Refusal>
  /** Whether the screen this browser shows is the Signals list (T115). */
  signalsListShown(): Promise<boolean>
}

/** Practitioner-app verb about ordering the Signals list on the hospital patient identifier (T125). */
export interface PractitionerSignalsListIppSort {
  /**
   * Sorts the open Signals list on the hospital patient identifier (IPP) with one gesture, from an unsorted state or a sort on another key:
   * on its own column, or on the identifiers column when the IPP shares it (that sort then ordering by IPP).
   */
  sortSignalsListOnIpp(): Promise<void>
}
