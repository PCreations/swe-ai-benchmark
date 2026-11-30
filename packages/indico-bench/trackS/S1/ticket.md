# Waiting list when a registration form is full

## Context

A registration form can have a capacity ("Limit registrations" / "Capacity" in the form settings). Once that many
people are registered, Indico refuses any further registration: the form shows "Registrations are complete" and
people simply cannot sign up. Organisers of popular events tell us they then lose track of everyone who was still
interested, and when somebody drops out they have no fair way to offer the freed place.

We want a **waiting list**: when the form is full, people can still register, but they are put in a queue instead of
being turned away.

## The need

- In the settings of a registration form, managers can switch on a waiting list. The option only makes sense for a
  form that has a capacity (it is offered together with the capacity; a form without a limit never fills up).
  It is off by default, and a change of this setting appears in the event log like the other form settings.
- While seats are available, nothing changes: registrations are processed exactly as today (completed, pending
  approval, awaiting payment...).
- When the form is full and the waiting list is on, a new registration submitted by a participant is **accepted "on
  the waiting list"** instead of being refused. It is a new registration state, shown as "On waiting list".
- Registrations on the waiting list **do not count towards the capacity**: the number of registrations shown against
  the capacity stays the number of people who actually hold a seat.
- Each registration on the waiting list has a **position**: 1 for the person who has been waiting the longest, 2 for
  the next one, and so on, in the order the registrations were submitted.
- When the form is full and the waiting list is off, the current behaviour is kept: the registration is refused.

## Acceptance criteria

1. A manager can enable the waiting list in the form settings of a form with a capacity, save, and find it still
   enabled when reopening the settings.
2. With a capacity of N and N people registered, the registration page tells visitors that all places are taken and
   that by registering they will be placed on the waiting list; submitting the form works and creates a registration
   "On waiting list".
3. The registrant then sees, on their registration page (the page they reach after submitting, or through the link
   in their email), that they are on the waiting list and their position (e.g. "position 2").
4. The confirmation email sent to the registrant says that the form was full, that they are on the waiting list, gives
   their position, and that they will be told if a place becomes available. If organiser notifications are enabled,
   the organisers' email says the registration went to the waiting list.
5. In the registration list of the form, managers see these registrations with the state "On waiting list", and the
   registration's details page says it is on the waiting list with its position. Managers can filter the list on
   that state like on any other.
6. Seat counts (e.g. "3 / 3" on the event page and in management) do not include waiting-list registrations.
7. A person on the waiting list can withdraw their registration like any other registrant; the people behind them
   move up one position.
8. A full form without a waiting list keeps refusing registrations as today.

## Expected interface

- `RegistrationForm.waiting_list_enabled` — boolean, default `False`.
- Form-settings field `waiting_list_enabled` (in the registration form settings page, next to the capacity).
- `RegistrationState.waitlisted` — new registration state, title "On waiting list".
- `Registration.waitlist_position` — 1-based position on the waiting list of its form; `None` when the registration
  is not on the waiting list.
