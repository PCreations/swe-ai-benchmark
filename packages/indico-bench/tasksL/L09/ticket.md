# Filter the contribution list by custom fields

## Context

Event managers can define custom fields for contributions (and abstracts). In the abstract list they can already
filter on those fields and choose which columns to show, but the contribution management list only offers filters on
session, track, type, status and registration of people/speakers, and never shows custom field values. Organisers who
use a single-choice custom field to classify contributions (e.g. "QA done: yes/no", "Poster category") cannot narrow
the list down to one category, and cannot even see the values in the list.

## Need

In the contribution management list, managers want to filter on single-choice custom fields and to show or hide
columns, including custom field columns, much like in the abstract list.

## Acceptance criteria

- The "customize list" dialog of the contribution management list shows, besides the existing filters, a section
  with the event's contribution custom fields. Single-choice custom fields offer their options as filter choices.
- When the manager selects one or more options of a single-choice field, the list only shows the contributions whose
  value for that field is one of the selected options. Filters on several fields, and on custom fields together with
  the existing filters (session, track, type, status, people, speakers), must all match.
- With no filter selected, all contributions are listed, as before. The existing filters keep working.
- In the same dialog the manager can choose which columns are visible: the Type, Session and Track columns, and one
  column per custom field (any field type). A visible custom field column shows each contribution's value in readable
  form (e.g. the option label for a single-choice field), or a placeholder when it has none. By default the Type,
  Session and Track columns are shown and no custom field column.
- The configuration is remembered for the manager's session and included in the "static URL" of the list, like the
  existing filters.
- The public (non-management) contribution list is not affected: it does not offer custom field filters.

## Expected interface

- `GET /event/<event_id>/manage/contributions/customize` (existing): the dialog HTML; each custom field filter choice
  is a checkbox named `field_<field_id>` whose value is the option id.
- `POST /event/<event_id>/manage/contributions/customize` (existing), form data:
  - `field_<field_id>`: selected option ids of a single-choice custom field (multiple values);
  - existing filters unchanged (`field_session`, `field_track`, `field_type`, `field_status`, `field_people`,
    `field_speakers`);
  - `visible_items`: JSON list of visible columns, containing `"type"`, `"session"`, `"track"` and/or custom field ids
    (integers).
  The JSON response keeps its `html` key with the rendered list.
