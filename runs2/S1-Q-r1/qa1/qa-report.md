## Bug 1: Event page says "You are registered for this event" to someone who is only on the waiting list
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. Open the settings of form "Participants" (event 1). Tick "Limit registrations" with a limit of 2, tick the waiting-list option, and save.
2. Log in as `alice` and register at /event/1/registrations/1/. Do the same as `bob`.
3. Log in as `admin` and register. The registration page says "You are on the waiting list at position 1".
4. As `admin`, open http://indico-qa.test:18080/event/1/.
**Expected**
The event page should reflect that the visitor is on the waiting list and not registered. The ticket says waiting-list registrations are a separate state, "On waiting list", and do not hold a seat.
**Observed**
The Registration box on the event page says "You are registered for this event." with "2 / 2", as it does for people who hold a seat. Nothing mentions the waiting list.
