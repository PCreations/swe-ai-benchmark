# Automatic promotion from the waiting list

## Context

Registration forms with a capacity can now have a waiting list: once the form is full, new registrations are
accepted "On waiting list", each with a position (1 = waiting the longest). Today nothing happens to these people
when a place frees up: the seat just stays empty until a manager notices, and the next visitor of the registration
page can take it before the people who have been waiting.

## The need

Whenever a seat becomes free in a form, the person at the head of the waiting list must get it automatically.

A seat becomes free when:

- a registration that holds a seat (completed, pending approval or awaiting payment) is **withdrawn** — by the
  registrant or by a manager;
- such a registration is **rejected** by a manager;
- such a registration is **deleted** by a manager;
- a manager **raises the capacity** of the form (or removes the limit altogether) in the form settings.

When that happens, the oldest waiting-list registration (position 1) is promoted, then the next one, and so on, as
many times as there are free seats. Removing the limit promotes everybody on the waiting list. Withdrawing, rejecting
or deleting a registration that was itself on the waiting list frees no seat (the people behind it simply move up).

A promoted registration gets the state it would have received if the form had not been full when it was submitted:

- **pending** if the form is moderated (unless the person was invited with "skip moderation"),
- otherwise **awaiting payment** if there is something to pay (payment enabled for the event and a non-zero price),
- otherwise **completed**.

## Acceptance criteria

1. Form with capacity 2, two completed registrations, three people on the waiting list: when one of the registered
   people withdraws, the person in position 1 becomes completed; the two others are now in positions 1 and 2.
2. Same situation, a manager raises the capacity from 2 to 4: the two first people on the waiting list are promoted,
   the third one is now in position 1.
3. Rejecting a pending registration, or deleting a registration, of a full form promotes the head of the waiting list
   in the same way.
4. On a moderated form, the promoted registration becomes pending (and then follows the usual approval flow); on a
   form with a fee and payment enabled it becomes "awaiting payment".
5. The promoted person receives an email telling them that a place became available and is now theirs, and what
   happens next (nothing more to do / wait for approval / proceed to payment, with the link to their registration).
   The subject of that email contains the words "waiting list".
6. Each promotion is written to the event log, with the name of the promoted person.
7. When nobody is waiting, freeing a seat behaves exactly as before.

## Expected interface

No new names: the existing pages and actions (withdrawal by the registrant or a manager, rejection, deletion, form
settings) trigger the promotion.

- The subject of the email sent to a promoted registrant contains "waiting list".
