# Weekly room bookings on several weekdays

## Context

In the room booking module, a weekly recurring booking always repeats on the weekday of its start date. Users who
need a room e.g. every Monday and Wednesday for a semester currently have to create two separate weekly bookings,
which is tedious and makes the two halves easy to get out of sync (one gets cancelled or edited, the other not).

## The need

When a booking repeats weekly (every week or every N weeks), the user can choose on which weekdays it takes place.
The choice is available wherever a recurring booking's dates are entered: the booking form on the landing page, the
room search filters (so availability and suggestions are computed for those weekdays), the booking modal and the
"edit booking" dialog.

## Acceptance criteria

- With weekly repetition, the user selects one or more weekdays (Monday to Sunday) with a weekday picker. By default
  the weekday of the start date is selected.
- The booking then has an occurrence on each selected weekday of each repeated week within the chosen date range,
  and on no other day. With "every 2 weeks", the selected weekdays are booked every other week, counting from the week
  of the start date (weeks run from Monday to Sunday).
- The booking's start and end dates are those of its first and last actual occurrence (e.g. a booking requested from
  a Sunday to a Saturday on Tuesdays and Thursdays starts on the Tuesday and ends on the Thursday).
- Weekdays only apply to weekly repetition: for single, daily or monthly bookings they are ignored and not stored.
- Refused as invalid input (nothing is booked): an unknown weekday value, or the same weekday given twice.
- If the chosen date range contains none of the selected weekdays, the search, the booking and the edit are refused
  with an error message saying that the date range does not include any of the selected weekdays.
- Room search with weekly repetition and weekdays shows availability, conflicts and the list of days for exactly
  those weekdays.
- Booking details show the selected weekdays. Weekly bookings created before this feature are shown (and edited) as
  repeating on the weekday of their start date.
- Editing a weekly booking can change its weekdays; its occurrences are updated accordingly (an ongoing booking is
  split, as already happens for other repetition changes).
- Booking e-mails and log entries describe the repetition with its weekdays, e.g. "weekly (Mon, Wed)" or
  "every 2 weeks (Tue, Thu)", weekdays in Monday-to-Sunday order.

## Expected interface

- Weekday values: `mon`, `tue`, `wed`, `thu`, `fri`, `sat`, `sun`.
- Reservation model (`Reservation`): new nullable column `recurrence_weekdays` (list of weekday values; `NULL` when not
  weekly).
- `POST /rooms/api/booking/create` and `PATCH /rooms/api/bookings/<booking_id>`: JSON body gets
  `recurrence_weekdays` (list) next to `start_dt`, `end_dt`, `repeat_frequency` (`NEVER`/`DAY`/`WEEK`/`MONTH`),
  `repeat_interval`, `room_id`, `reason`. Invalid input → HTTP 422.
- `GET /rooms/api/bookings/<booking_id>` (booking details): JSON key `recurrence_weekdays`.
- Query parameter `recurrence_weekdays` (repeatable) next to `start_dt`, `end_dt`, `repeat_frequency`,
  `repeat_interval` on `GET /rooms/api/rooms/search` (whose `availability_days` lists the days of the requested
  occurrences), `GET /rooms/api/suggestions`, `GET|POST /rooms/api/timeline`, `GET /rooms/api/events` and
  `GET /rooms/api/bookings/<booking_id>/edit/calendars`.
