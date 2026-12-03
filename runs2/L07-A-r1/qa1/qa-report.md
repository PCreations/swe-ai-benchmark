## Bug 1: Reminder form accepts form/tag ids that do not belong to the event, and the reminder then goes to all participants
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. In "Bench Conference 2027", create a second registration form (e.g. "Exhibitors") and register at least one participant in each of the two forms.
2. Clone the event once, together with its registration forms (the clone is event 2, so its forms and tags have ids that do not belong to event 1). Do this as `admin`, because `manager` cannot pick a target category.
3. As `manager`, open Reminders of event 1 and note the CSRF token of the page.
4. Submit `POST /event/1/manage/reminders/add` with `schedule_type=now`, `send_to_participants=y`, `reply_to_address=manager@example.org`, `message=X` and `forms=<id of a registration form of the cloned event 2>`. Repeat with `tags=<id of a tag of the cloned event>`. Repeat again with `forms=abc`.
**Expected** A form or tag value that is not a registration form or tag of this event is refused with a validation error, like any invalid choice. The reminder is not created and nothing is sent. The ticket says the filter is restricted to the event's chosen forms/tags.
**Observed** All three requests answer HTTP 200 `{"success":true}`. Each one creates a reminder with no form or tag restriction, shown as empty when edited. The reminder is sent immediately to every active participant of event 1, which is the unfiltered behaviour the restriction is meant to prevent.
