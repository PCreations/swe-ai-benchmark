## Bug 1: Editing the weekdays of an ongoing weekly booking does not split it; past occurrences are lost
**Steps to reproduce** (from the seeded state)
1. Log in as `admin`. As admin, create a location and two rooms through the room administration (e.g. "Room A", "Room B").
2. Create a weekly booking (every 1 week) in Room A with weekdays Friday, Saturday and Sunday. It must start today at a time a minute or two from now and end about two weeks later (e.g. today 15:15 to 18 Dec 23:50). Via `POST /rooms/api/booking/create` with `recurrence_weekdays: ["fri","sat","sun"]`.
3. Wait until the start time has passed, so the booking is ongoing and today's occurrence has started.
4. Edit the booking (booking details, then the pencil / edit dialog, or `PATCH /rooms/api/bookings/<id>`) and change the weekdays to Monday and Saturday. Keep the same start date and end date.
5. Open the booking details of the original booking, and look for any other booking created by the edit.

**Expected**
"Editing a weekly booking can change its weekdays; its occurrences are updated accordingly (an ongoing booking is split, as already happens for other repetition changes)." The occurrences already started or past (today's) should stay as they were on the original booking. A new booking should carry the new weekdays from then on.

**Observed**
No split happens and no new booking appears. The same booking is modified in place. Its start date jumps to the first new occurrence (Sat 05/12/2026 in my run), and today's occurrence of the ongoing booking (Fri 04/12/2026) disappears from it, so that day is no longer booked. The same happened when I edited the weekdays and the interval of another ongoing weekly booking: it shrank to a single occurrence and the already-started day was dropped. Editing an ongoing daily booking into a weekly one did not split it either.

Everything else I checked worked as the ticket describes:
- the weekday picker and its default
- the day-range rule (Sunday to Saturday on Tue/Thu starts on the Tuesday and ends on the Thursday)
- "every 2 weeks"
- ignoring weekdays for single, daily and monthly bookings
- 422 for an unknown or duplicated weekday
- the "date range does not include any of the selected weekdays" error on create, edit, search, suggestions, events and edit calendars
- the search, timeline and edit calendars results
- the booking details
- the e-mail and log wording
