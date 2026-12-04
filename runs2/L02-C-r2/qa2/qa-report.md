## Bug 1: Editing the weekdays of an ongoing weekly booking does not split it; the already-past occurrence disappears
**Steps to reproduce** (from the seeded state)
1. As admin, create a room (Administration > Room Booking > Locations > Add room), e.g. "Room A".
2. Log in as `carol` and create (via the booking form or `POST /rooms/api/booking/create`) a weekly booking (every 1 week) in that room, weekdays Mon and Fri, starting today (Fri 2026-12-04) at a time a couple of minutes from now (e.g. 15:15–15:16) and ending 2026-12-28 at the same end time.
3. Wait until the first occurrence (today) is over, so the booking is ongoing.
4. Open the booking, click edit (or `PATCH /rooms/api/bookings/<id>` with the original start_dt), change the weekdays to Mon and Wed (leave everything else unchanged) and save.
5. Open the booking details and `GET /rooms/api/bookings/<id>`; check "My bookings".

**Expected**
"Editing a weekly booking can change its weekdays; its occurrences are updated accordingly (an ongoing booking is split, as already happens for other repetition changes)." The past occurrence (Fri 04/12) should stay in the original booking, and the new weekdays should apply to a separate booking for the remaining period.

**Observed**
No second booking is created. The same booking is modified in place: its start date becomes Mon 2026-12-07, the history says "The start date was changed from '4 Dec 2026' to '7 Dec 2026'", and the occurrence of Fri 4 Dec that already took place no longer appears anywhere. Only one booking exists, with occurrences 07/12, 09/12, 14/12, 16/12, 21/12, 23/12, 28/12.

## Bug 2: Booking modal shows the requested end date instead of the last actual occurrence
**Steps to reproduce**
1. Log in as `carol`, go to Book a Room, choose "Recurring booking", every 1 Week, select only Mon and Wed, dates 01/02/2027 to 28/02/2027, 10:00–11:00, and click Search.
2. Click the room card, then "Start booking".

**Expected**
The booking's start and end dates are those of its first and last actual occurrence (ticket: "a booking requested from a Sunday to a Saturday on Tuesdays and Thursdays starts on the Tuesday and ends on the Thursday"), so the dialog should show Mon 01/02/2027 — Wed 24/02/2027.

**Observed**
The "Create Booking" dialog shows "Mon 01/02/2027 — Sun 28/02/2027" (the requested range) with "Weekly (Mon, Wed), 8 occurrences". After creation, the confirmation e-mail and booking details say the booking ends Wednesday 24/02/2027, so the dialog disagrees with the resulting booking.
