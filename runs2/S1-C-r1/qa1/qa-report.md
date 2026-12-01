## Bug 1: Event page says "You are registered for this event" to someone who is only on the waiting list
**Steps to reproduce**
1. As `manager`, open Registration > Edit settings of form "Participants": tick "Limit registrations" with limit 2, tick the waiting list option, tick "Publish number of registrations", save.
2. Register `alice` and `bob` on the form (form is now 2 / 2).
3. Log in as `carol` and register on the form (she goes on the waiting list, position 1).
4. As `carol`, open the event page http://indico-qa.test:18080/event/1/.
**Expected** (ticket: waiting-list registrations are a different state, "On waiting list", and do not hold a seat)
The event page should not present Carol as simply registered; it should show that she is on the waiting list.
**Observed**
The Registration block of the event page says "You are registered for this event." with the seat count and "See details", with no mention of the waiting list. (Observed with the `manager` account while on the waiting list.)

## Bug 2: Registration stats page counts waiting-list registrations and says "event full" while a seat is free
**Steps to reproduce**
1. Form with limit 2 and waiting list on; `alice` and `bob` registered, `carol` and `admin` registered on the waiting list (they fall on the waiting list).
2. As `manager`, open http://indico-qa.test:18080/event/1/manage/registration/1/stats/.
3. Have `alice` withdraw her registration (the form then shows 1 / 2 in management and on the event page), and reopen the stats page.
**Expected** (ticket criterion 6: waiting-list registrations do not count towards seats)
The numbers shown against the capacity only count people who hold a seat; with 1 of 2 seats taken the form is not full.
**Observed**
Step 2: stats "Overview" shows 4 "Registrations" (waiting-list ones included). Step 3: with only 1 / 2 seats held, the stats page shows "Availability: event full" and a total of 2 registrations (the waiting-list registration counted).

## Bug 3: Waiting-list registrant is still told the form is full after a seat has been freed
**Steps to reproduce**
1. Form with limit 2, waiting list on; `alice`, `bob` registered; `manager` registered and put on the waiting list (position 1, after earlier waiting-list registrants withdrew).
2. `alice` withdraws her registration (management shows 1 / 2).
3. As `manager`, open http://indico-qa.test:18080/event/1/registrations/1/.
**Expected** (ticket: waiting-list registrants "will be told if a place becomes available")
Either the registrant is told a place is available, or no message states the form is full while only 1 of 2 seats is taken.
**Observed**
The page still says "The registration form is full. You are at position 1 on the waiting list." although the form shows 1 / 2, and no email about an available place was sent (no new email in the mailbox beyond the withdrawal notices).
