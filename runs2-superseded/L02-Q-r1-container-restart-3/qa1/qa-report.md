## Bug 1: No weekday picker in the booking form on the landing page
**Steps to reproduce** (from the seeded state)
1. Log in as `alice` / `qa-password-123`.
2. Open http://indico-qa.test:18100/rooms/ (the "Start your booking..." form on the Room Booking landing page).
3. Select "Recurring booking". "Every 1 Week" is shown by default.
4. Look at the form, and try changing the number to 2, or the unit to Week again.

**Expected**
With weekly repetition, the user can choose the weekdays (Mon–Sun) with a weekday picker, with the weekday of the start date selected by default. The ticket says the choice is available in "the booking form on the landing page".

**Observed**
The landing page form has only "Every [number] [Week/Month]", the date range, the times and the room text field. There is no weekday picker, so weekdays cannot be chosen there. Clicking Search opens the search page with no weekdays chosen. The picker only appears afterwards, in the "Weekly" filter dropdown of the search page (and in the booking modal and the edit dialog).
