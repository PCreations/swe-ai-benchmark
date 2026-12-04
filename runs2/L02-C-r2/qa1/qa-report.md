## Bug 1: No weekday picker in the landing-page booking form
**Steps to reproduce**
1. Log in as `alice` (password `qa-password-123`) and open http://indico-qa.test:18100/rooms/book.
2. Select "Recurring booking". Leave the repetition as "Every 1 Week".
3. Look at the form (repetition, date range, times, room name).

**Expected**
With weekly repetition, a weekday picker (Monday to Sunday) is shown. By default it has the weekday of the start date selected, and the user can select several weekdays (ticket: "The choice is available wherever a recurring booking's dates are entered: the booking form on the landing page…", "the user selects one or more weekdays … with a weekday picker").

**Observed**
No weekday picker anywhere in the form. The user can only choose the interval, the unit, the date range and the times, so the form can't request weekdays at all.

## Bug 2: No weekday picker in the room search filters
**Steps to reproduce**
1. Log in as `alice`.
2. Open http://indico-qa.test:18100/rooms/book?recurrence=every&number=1&interval=week&sd=2026-12-07&ed=2027-01-01&st=15%3A00&et=16%3A00
3. Click the "Weekly" filter, then click the date range filter ("Mon 7 Dec - Fri 1 Jan").

**Expected**
The recurrence/date filters offer a weekday picker for weekly repetition, so availability and suggestions are computed for the chosen weekdays (ticket: "the room search filters").

**Observed**
The "Weekly" dropdown only has Single / Daily / Every N Week(s), and the date dropdown only has a calendar. There is no way to choose weekdays. Room availability shown in the list is always for the weekday of the start date.

## Bug 3: No weekday picker in the "Edit a booking" dialog
**Steps to reproduce**
1. Log in as `alice`. Open http://indico-qa.test:18100/rooms/booking/2 (a weekly booking on Tuesday and Thursday).
2. Click the pencil (edit) icon at the top right of "Booking Details".

**Expected**
The edit dialog shows the booking's weekdays (Tue, Thu selected) in a weekday picker and lets the user change them (ticket: "the 'edit booking' dialog", "Editing a weekly booking can change its weekdays").

**Observed**
The dialog shows only "Every 1 Week", the date range 08/12/2026 → 24/12/2026 and the times. There is no weekday picker, so the weekdays cannot be seen or changed from the dialog.

## Bug 4: Booking details do not show the selected weekdays
**Steps to reproduce**
1. Log in as `alice`.
2. Create a booking in room 1/1-2 from 08/12/2026 to 24/12/2026, 08:00–09:00, every week on Tuesday and Thursday. I did this through `POST /rooms/api/booking/create`, because the web forms have no weekday picker (see bugs 1–3).
3. Open http://indico-qa.test:18100/rooms/booking/2 (the booking details).

**Expected**
The booking details show the selected weekdays, e.g. "Weekly (Tue, Thu)" (ticket: "Booking details show the selected weekdays").

**Observed**
The details page only says "Weekly, 6 occurrences". The weekdays are not displayed anywhere on the page.

(The booking API, e-mails and log entries do show the weekdays correctly.)
