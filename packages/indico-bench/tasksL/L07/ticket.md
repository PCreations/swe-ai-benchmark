# Send event reminders only to some participants (by registration form and/or tag)

## Context

Event managers can schedule reminders that are emailed to explicit addresses, to the event's speakers and/or to "all
participants" (every active registrant of the event). Conferences often have several registration forms (e.g.
"Participants", "Exhibitors", "Staff") and use registration tags (e.g. "Dinner", "Visa needed") to group people.
Today a reminder about, say, the gala dinner can only go to everybody, which annoys the people it does not concern.

## Need

When a reminder is sent to participants, managers want to restrict it to the participants of chosen registration forms
and/or to participants carrying chosen registration tags.

## Acceptance criteria

- In the reminder add/edit dialog, when "Participants" is selected, the manager can additionally:
  - pick registration forms ("Filter by forms"); this choice is only offered when the event has more than one
    registration form;
  - pick registration tags ("Filter by tags") and say whether participants must have all of the selected tags
    ("All tags must be present") or at least one of them (default); these are only offered when the event has
    registration tags.
  These options are only visible while "Participants" is checked.
- The choices are saved with the reminder and shown again when editing it.
- Participant recipients of a reminder are the active registrants of the event (as today) restricted to:
  - registrants of one of the selected forms, if forms are selected;
  - registrants having at least one of the selected tags, or all of them when "All tags must be present" is set, if
    tags are selected;
  - both restrictions at once when both are set.
  Without any form or tag selected, the reminder goes to all participants, as before.
- Explicit email addresses and speakers are not affected by these filters.
- The recipient preview and the actual sending use the same rules.
- When an event is cloned together with its registration forms, its reminders keep their form/tag restrictions,
  pointing to the cloned forms and tags of the new event.

## Expected interface

- `EventReminder.forms`: set of `RegistrationForm` the reminder is restricted to (empty = no restriction).
- `EventReminder.tags`: set of `RegistrationTag` the reminder is restricted to (empty = no restriction).
- `EventReminder.all_tags`: boolean, `False` by default; `True` means all selected tags are required.
- `EventReminder.all_recipients` (existing) applies the restrictions.
- Reminder form (`POST /event/<event_id>/manage/reminders/add` and `POST /event/<event_id>/manage/reminders/<reminder_id>/`):
  new fields `forms` (multiple values: registration form ids), `tags` (multiple values: registration tag ids) and
  `all_tags` (checkbox).
