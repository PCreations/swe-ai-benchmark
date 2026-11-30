# Managers handle the waiting list by hand

## Context

Registration forms with a capacity can have a waiting list. Waiting-list registrations have the state "On waiting
list" and a position (1 = next in line), and the head of the waiting list is promoted automatically whenever a seat
frees up (withdrawal, rejection, deletion, capacity raised), with an email to the promoted person and an entry in the
event log.

Organisers now need to intervene by hand: give a seat to a speaker who registered late, or move somebody who cannot
come after all back to the queue.

## The need

In the registration management of a form:

- **Filter** the registration list to show only the waiting list.
- **Promote** a given waiting-list registration, whatever its position (out of order). A promotion needs a free seat.
  If the form is full, the promotion is refused with a message explaining that there is no free seat, unless the
  manager explicitly chooses to force it, in which case the registration is promoted even though the capacity is
  then exceeded. A manual promotion works like an automatic one: the registration gets the state it would have had on
  a free form (pending / awaiting payment / completed), the person receives the same "a place is now yours" email
  (subject containing "waiting list"), and the promotion is logged.
- **Move back to the waiting list** a registration that holds a seat (completed, pending or awaiting payment). It is
  placed at the **end** of the waiting list. The seat it frees goes to the person at the head of the waiting list
  (another person than the one just moved back), exactly as for any freed seat. A registration that has already been
  paid cannot be moved back to the waiting list, and neither can a withdrawn or rejected one. The person concerned is
  informed by email that their registration is now on the waiting list. The action is logged.
- Positions are always consecutive (1, 2, 3...) and follow the order in which people entered the waiting list:
  promoting someone out of order makes the people behind them move up; a registration moved back gets the last
  position.

These actions are available from the registration's details page in management (buttons "Promote" and "Move to
waiting list"), for managers with the registration management or moderation permission. Refusals are shown to the
manager as an error message.

## Acceptance criteria

1. In the registration list, a manager can filter on the state "On waiting list" and see only those registrations.
2. With a free seat, promoting the person in position 3 gives them the seat (state completed on a simple free form),
   sends them the email, and the people formerly in positions 4, 5... are now 3, 4...
3. With no free seat, promoting is refused ("no free seat") and nothing changes; with the "force" option it succeeds
   and the form has one registration more than its capacity.
4. Moving a completed registration back to the waiting list puts it in the last position; if somebody else was
   waiting, the person in position 1 is promoted into the freed seat.
5. Trying to promote a registration that is not on the waiting list, or to move back a registration that is already
   on it, withdrawn, rejected or paid, is refused with an error message and changes nothing.

## Expected interface

- `POST /event/<event_id>/manage/registration/<reg_form_id>/registrations/<registration_id>/waitlist/promote`
  — promotes the registration; optional form field `force=1` to promote even when no seat is free.
- `POST /event/<event_id>/manage/registration/<reg_form_id>/registrations/<registration_id>/waitlist/demote`
  — moves the registration back to the end of the waiting list.
- Both answer with JSON containing `"success": true` when the action was done, or with HTTP 400 and an error message
  when it is refused.
