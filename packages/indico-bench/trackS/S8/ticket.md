# Priority on the waiting list

## Context

Registration forms with a capacity can have a waiting list. Waiting-list registrations have the state "On waiting
list" and a position (1 = next in line), in the order in which people joined the waiting list. Whenever a seat frees
up, the head of the waiting list is promoted automatically; managers can also promote a given registration by hand or
move a registration back to the end of the waiting list. The registrant sees their position on their registration
page, and the CSV and Excel exports of the registration list have a "Waiting list position" column.

Organisers now want some people on the waiting list (speakers, members of the organising institute, people who were
promised a seat) to get the next free seats before everybody else, without having to watch the list and promote them
by hand one by one.

## The need

1. **Marking.** A manager can mark a waiting-list registration as **priority**, and remove the mark again. This is
   done from the registration's details page in management (a button next to "Promote", with the current priority
   visible on the page) and is also available as an endpoint. Only registrations that are on the waiting list can be
   marked or unmarked; for any other registration (completed, pending, awaiting payment, withdrawn, rejected...) the
   action is refused with an error message and nothing changes. The action is available to managers with the
   registration management or moderation permission, like promoting by hand. Each change is written to the event log.
2. **Order of the waiting list.** Priority registrations come before all the other registrations on the waiting list.
   Within the priority registrations, and within the others, the order stays the order in which people joined the
   waiting list (not the order in which they were marked). Removing the mark puts the registration back at its normal
   place among the non-priority registrations.
3. **Promotion.** Automatic promotion (when a seat frees up) always takes the head of this order: priority
   registrations are promoted first, in their order, then the others.
4. **Positions.** Waiting-list positions follow this order and stay consecutive (1, 2, 3...). The position shown to the
   registrant on their registration page, and everywhere else a position is shown, reflects it: when someone who
   joined later is given priority, the people behind them in the new order move down by one.
5. **Leaving the waiting list.** The priority mark only matters on the waiting list: when a registration is promoted it
   loses the mark, so a registration moved back to the waiting list later goes to the end without priority.
6. **Export.** The CSV and Excel exports of the registration list of a form with a waiting list have a column titled
   "Priority", saying "Yes" for priority registrations and left empty otherwise.

## Acceptance criteria

1. A manager marks the registration in position 3 as priority: it is now in position 1, and the former positions 1
   and 2 are now 2 and 3. The registrant of the former position 2 sees position 3 on their registration page.
2. Two people, A (who joined first) and B, are marked as priority, B before A. The next seat that frees up goes to A,
   the following one to B, and only then to the first non-priority person.
3. Removing the mark from a registration puts it back at its place in the order of arrival among the non-priority
   registrations.
4. Trying to mark a registration that is not on the waiting list is refused with an error message and changes
   nothing; a user who does not manage the registrations of the event cannot mark anyone.
5. The CSV export of a form with a waiting list has a "Priority" column, filled for priority registrations and empty
   for the others.

## Expected interface

- `Registration.waitlist_priority` — boolean, default `False`; `True` when the registration is marked as priority.
- `POST /event/<event_id>/manage/registration/<reg_form_id>/registrations/<registration_id>/waitlist/priority`
  — form field `priority`: `1` to mark the registration as priority, `0` to remove the mark. Answers with JSON
  containing `"success": true` when done, HTTP 400 with an error message if the registration is not on the waiting
  list, and HTTP 403 for users who do not manage the event's registrations.
- Export column title "Priority" (CSV and Excel exports of the registration list).
