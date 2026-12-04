## Bug 1: "Edit booking" dialog cannot save a weekday-only change, and sends the old weekdays when other fields change
**Steps to reproduce**
1. Log in as `admin`, create two rooms in a location (Room Booking admin).
2. Log in as `alice` and create a weekly booking (every 1 week) on Tue and Thu, e.g. 08/12/2026 10:00-11:00 to 07/01/2027 (via the booking form on the landing page, or `POST /rooms/api/booking/create`).
3. Open `/rooms/booking/<id>`, click the pencil icon (Edit a booking).
4. In the weekday picker click "Fri" (so Tue, Thu, Fri are selected). The "Booking after changes" preview updates to 14 occurrences.
5. Look at "Save changes".
6. Then also change the end time from 11:00 to 12:00 and click "Save changes".

**Expected**
Changing the weekdays is a change to the booking: "Save changes" becomes enabled, and saving stores Tue, Thu, Fri (ticket: "Editing a weekly booking can change its weekdays; its occurrences are updated accordingly").

**Observed**
- With only the weekday change, "Save changes" stays disabled, so the weekdays cannot be saved.
- After also changing the end time, "Save changes" becomes enabled, but the PATCH request sent to `/rooms/api/bookings/<id>` contains `"recurrence_weekdays":["tue","thu"]` (without Fri). The booking is saved with Tue/Thu only, although the picker and the preview showed Fri selected.

## Bug 2: Weekday selection is lost when the search page is reloaded or its URL is shared
**Steps to reproduce**
1. Log in as `alice`, open `/rooms/book`, choose "Recurring booking", select Mon and Wed only (deselect the default weekday), click Search.
2. Look at the page URL: `/rooms/book?recurrence=every&number=1&interval=week&sd=...&ed=...&st=...&et=...`. It has no weekday information.
3. Reload the page and open the "Weekly" filter in the filter bar.

**Expected**
The room search filters keep the chosen weekdays, so that the availability and suggestions are computed for those weekdays (ticket: room search filters with weekdays).

**Observed**
After the reload only the weekday of the start date (Fri) is selected, and the room availability shown is for that weekday instead of Mon/Wed. The same happens if the URL is opened in another tab.

## Bug 3: Editing the weekdays of a booking that has already started removes today's occurrence and does not split the booking
**Steps to reproduce**
1. Log in as `admin`. With `POST /rooms/api/booking/create`, create a weekly booking in a room that starts a couple of minutes in the future today (Fri 04/12/2026, e.g. 13:46), ends 28/12/2026, weekdays `["mon","fri"]`. Wait until the start time has passed (the first occurrence, today, is now ongoing).
2. `PATCH /rooms/api/bookings/<id>` with the same start/end dates and `recurrence_weekdays` set to `["mon","wed"]` (or `["tue","thu"]`).
3. `GET /rooms/api/bookings/<id>` and look for a second booking.

**Expected**
An ongoing booking whose repetition changes is split (ticket: "an ongoing booking is split, as already happens for other repetition changes"): today's ongoing occurrence is kept in the original booking and the new weekdays apply to a new booking.

**Observed**
No new booking is created. The same booking is modified in place: its start date moves to 07/12/2026 (for `mon, wed`) and today's ongoing occurrence disappears. Changing the interval of an ongoing booking from 1 to 2 weeks also does not split it. (I could not create bookings in the past, so only a booking started earlier today could be tried.)
