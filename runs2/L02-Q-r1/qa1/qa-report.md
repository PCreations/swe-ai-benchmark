## Bug 1: No weekday picker on the landing-page booking form
**Steps to reproduce**
1. Log in as `alice` and open http://indico-qa.test:18100/rooms/book.
2. Select "Recurring booking".
3. Leave "Every 1 Week" as it is (or set any N weeks).
**Expected** With weekly repetition the user can select one or more weekdays (Monday to Sunday) with a weekday picker, defaulting to the weekday of the start date (ticket: "the booking form on the landing page").
**Observed** The form only shows "Every [N] [Week]", the date range, the times and the Search button. There is no weekday picker, and the search URL carries no weekdays.

## Bug 2: No weekday picker in the room search filters
**Steps to reproduce**
1. Log in as `alice` and open http://indico-qa.test:18100/rooms/book?recurrence=every&number=1&interval=week&sd=2027-02-01&ed=2027-02-28&st=09%3A00&et=10%3A00
2. Click the "Weekly" filter button at the top left.
**Expected** The recurrence filter offers a weekday picker for weekly repetition, so availability is computed for those weekdays (ticket: "the room search filters").
**Observed** The dropdown only offers Single booking / Daily / Every [N] [Week/Month]. There is no weekday choice, so the search UI cannot filter on weekdays.

## Bug 3: No weekday picker in the "Edit a booking" dialog
**Steps to reproduce**
1. Log in as `alice` and open http://indico-qa.test:18100/rooms/booking/1 (a weekly booking on Tue/Thu, 5–14 Jan 2027).
2. Click the pencil (edit) icon in the Booking Details dialog.
**Expected** The edit dialog shows the booking's selected weekdays (Tue, Thu) and lets the user change them (ticket: "the 'edit booking' dialog"; "Editing a weekly booking can change its weekdays").
**Observed** The dialog shows only "Recurring booking – Every 1 Week", the date range and the times. There is no weekday picker, and the existing weekdays are not shown.

## Bug 4: Booking details do not show the selected weekdays
**Steps to reproduce**
1. Log in as `alice` and open http://indico-qa.test:18100/rooms/booking/1 (weekly booking on Tue/Thu created via the API with `recurrence_weekdays: ["tue","thu"]`).
2. Look at the repetition line of the Booking Details dialog.
**Expected** Booking details show the selected weekdays (ticket: "Booking details show the selected weekdays").
**Observed** The dialog shows only "Weekly, 4 occurrences". The weekdays appear nowhere on the page.

