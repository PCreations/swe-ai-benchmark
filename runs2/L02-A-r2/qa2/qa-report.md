## Bug 1: Editing the weekdays of a booking that has already started fails with HTTP 500
**Steps to reproduce** (from the seeded state; the booking and room are created through the application, as admin)
1. Log in as `admin`. Create a location and at least one room (Room Booking > Administration > Locations).
2. As `admin`, `POST /rooms/api/booking/create` with `room_id` = that room, `repeat_frequency` = `WEEK`, `repeat_interval` = 1, `recurrence_weekdays` = `["wed","thu"]`, `start_dt` = today's date at a time a minute or two ahead, `end_dt` = a date about a month later (any time), and a `reason`. Today is a Wednesday, so the first occurrence is today.
3. Wait until that first occurrence has ended, so the booking is ongoing and has a past occurrence.
4. `PATCH /rooms/api/bookings/<id>` with the same values, except `recurrence_weekdays` = `["tue","fri"]`. The same happens with `["fri"]`, or with any set that drops the weekday of the already-past occurrence.

**Expected**
The weekdays are changed. The ongoing booking is split, as already happens for other repetition changes (ticket: "Editing a weekly booking can change its weekdays; its occurrences are updated accordingly (an ongoing booking is split…)").

**Observed**
HTTP 500, "Something went wrong", message "Reservation has no valid occurrences". The booking is left unchanged. For comparison, changing the weekdays so that the past weekday is kept (e.g. Wed,Thu to Wed,Fri) succeeds. Changing the same booking to daily also succeeds.

## Bug 2: In the "Edit a booking" dialog the weekday picker does not behave like a toggle
**Steps to reproduce**
1. Log in as `alice`. On Book a Room, choose "Recurring booking", every 1 week, select Mon and Fri (click Mon, then Wed to deselect, then Fri), dates 02/12/2026 to 30/12/2026, 21:00-22:00, and click Search.
2. Open a room, click "Start booking", choose "I'll be using it myself", enter a reason, and click "Create Booking". The booking is created as Weekly (Mon, Fri).
3. Open the booking details (/rooms/booking/<id>) and click the pencil icon to edit.
4. In the weekday picker (Mon and Fri highlighted), click "Wed". Then click "Mon".
5. Watch the picker buttons and the occurrence counter at the top right of the Occurrences panel.

**Expected**
Each click toggles that weekday, and the picker shows the current selection. After step 4 the selection is Wed and Fri.

**Observed**
The picker always shows Mon and Fri highlighted, whatever is clicked. The occurrence count changes, but each click is applied to the original selection instead of the current one. Clicking Wed gives 11 occurrences (Mon, Wed, Fri). Clicking Mon afterwards gives 4 (Fri only) instead of Wed and Fri. Clicking Mon again still gives 4. A selection such as Tue+Thu cannot be built up from Mon+Fri. The same picker works correctly on the Book a Room page and in the room-search filter dropdown.

## Bug 3: Room search with no matching weekday shows "No known spaces match your query" instead of the date-range error
**Steps to reproduce**
1. Log in as `alice`.
2. Open http://indico-qa.test:18100/rooms/book?recurrence=every&number=1&interval=week&wd=sat&sd=2026-12-07&ed=2026-12-08&st=09%3A00&et=10%3A00 (weekly on Saturday only, range Mon 7 Dec to Tue 8 Dec).

**Expected**
The search is refused with an error message saying that the date range does not include any of the selected weekdays (ticket: "the search, the booking and the edit are refused with an error message…").

**Observed**
The page shows the generic red message "No known spaces match your query". The search request returns HTTP 418 with the right message, but the message is not shown anywhere on the page (no toast, no dialog).

## Bug 4: `recurrence_weekdays: null` on a weekly booking is refused with a misleading error
**Steps to reproduce**
1. Log in as `carol`.
2. `POST /rooms/api/booking/create` with `room_id` of an existing room, `reason`, `repeat_frequency` = `WEEK`, `repeat_interval` = 1, `start_dt` = 2027-04-05T09:00:00, `end_dt` = 2027-04-30T10:00:00, `recurrence_weekdays` = `null`.
3. Send the same body without the `recurrence_weekdays` key, and again with `[]`.

**Expected**
Behaviour consistent with the other two forms. Omitting the key, or sending `[]`, creates a booking on the start date's weekday (Monday). Sending `null` should be treated the same way (the ticket says "By default the weekday of the start date is selected"), or refused as invalid input with HTTP 422.

**Observed**
Without the key, or with `[]`, the booking is created. With `null` the response is HTTP 418 "Reservation has no valid occurrences", although the range contains Mondays.

## Bug 5: "Create Booking" modal shows the requested dates, not the first and last occurrence
**Steps to reproduce**
1. Log in as `alice`. Open http://indico-qa.test:18100/rooms/book?recurrence=every&number=1&interval=week&wd=mon&wd=fri&sd=2026-12-02&ed=2026-12-30&st=21%3A00&et=22%3A00 (2 Dec 2026 is a Wednesday).
2. Open a room and click "Start booking".

**Expected**
The booking's start and end are those of its first and last actual occurrence (ticket). That is Fri 04/12/2026 to Mon 28/12/2026.

**Observed**
The modal shows "Wed 02/12/2026 — Wed 30/12/2026" with "Weekly (Mon, Fri), 8 occurrences". After booking, the booking details page shows "Fri 04/12/2026 — Mon 28/12/2026". The two do not match.
