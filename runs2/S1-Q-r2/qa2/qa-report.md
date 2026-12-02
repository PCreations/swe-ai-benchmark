## Bug 1: Event page says "You are registered for this event" to someone who is only on the waiting list
**Steps to reproduce**
1. Log in as `manager`, open the settings of form "Participants" (event 1), enable "Limit registrations" with capacity 2, enable "Waiting list", enter a recipient for organiser notifications, save.
2. Register `alice` and `bob` on the form (choose a value in "Participant list"), then register `manager` as well (the form is full, so manager goes on the waiting list).
3. As `manager`, open http://indico-qa.test:18080/event/1/.
**Expected**
The person is on the waiting list, not registered with a seat (ticket: waiting-list registrations are a separate "On waiting list" state and do not hold a seat); the event page should not tell them they are registered.
**Observed**
The Registration box on the event page says "You are registered for this event." with a "See details" link, as for a seat holder.
