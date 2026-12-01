## Bug 1: Event page says "You are registered for this event" to someone who is only on the waiting list
**Steps to reproduce**
1. Log in as `manager`. In the form settings of "Participants" (event 1), enable "Limit registrations" with capacity 2 and enable "Waiting list". Also enable "Publish registration count" and save.
2. Have `alice` and `bob` register (both are "Completed", 2 / 2).
3. Log in as `manager` and register on the form. The registration page says "You are on the waiting list" (position 1).
4. As `manager`, open http://indico-qa.test:18080/event/1/ and look at the "Registration" box.

**Expected**
The ticket (criterion 3, and the "On waiting list" state) says a person on the waiting list is not a registrant holding a seat. The event page should not tell them they are registered. It should say that they are on the waiting list, or at least not "registered".

**Observed**
The event page's Registration box says "You are registered for this event." next to "2 / 2" and "See details". It does not mention the waiting list.
