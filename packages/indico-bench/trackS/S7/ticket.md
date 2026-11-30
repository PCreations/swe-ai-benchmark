# Waiting list reporting

## Context

Registration forms with a capacity can have a waiting list (state "On waiting list", with a position; automatic and
manual promotion; payment deadlines for promoted registrations on paid forms) and registrants can transfer their seat.
Organisers now ask to see the waiting list in the places where they already look at their numbers, and participants
would like to know how long the queue is.

## The need

1. **Exports.** When managers export the registration list of a form to CSV or Excel, the file contains a column
   titled "Waiting list position" giving, for each registration, its current position on the waiting list (1, 2,
   3...), and left empty for registrations that are not on the waiting list. The column is present for forms that
   have the waiting list enabled.
2. **Management overview.** On the registration management page of the event (the list of registration forms) and on
   the management page of a form, each form shows its active registrations against its capacity (e.g. "48 / 50") and,
   when its waiting list is enabled, how many registrations are on the waiting list (e.g. "12 on the waiting list").
3. **Public pages.** When a form publishes its number of registrations ("Publish number of registrations" setting),
   the public registration page of that form shows its number of registrations against its capacity and, for a form
   whose waiting list is enabled, "N on the waiting list" (e.g. "3 on the waiting list"); the public page listing the
   event's registration forms says the same next to the registration count. When the number of registrations is not
   published, no waiting-list count is shown on these pages either.

## Acceptance criteria

1. Exporting to CSV a form with two people on the waiting list gives a "Waiting list position" column containing 1
   and 2 for them and nothing for the other registrations; the Excel export has the same column.
2. The management list of registration forms shows, for a form with capacity 50, 48 seat holders and 12 people
   waiting: "48 / 50" and "12 on the waiting list".
3. The public registration page of a form that publishes its registration count and has three people waiting shows
   "3 on the waiting list"; with the count not published, it shows no such count.

## Expected interface

- Export column title "Waiting list position" (CSV and Excel exports of the registration list).
- The text "N on the waiting list" (N being the number of registrations on the waiting list) on the management
  list of registration forms, on the public registration page of a form and on the public list of forms.
