# Customizable e-mail to invite people to a survey

## Context

Survey managers can already send the link of a survey by e-mail from the survey management page ("Send links"),
but the dialog is limited: an old-style form where every recipient address must be typed by hand, one per line, and
the link is always rendered as a raw URL. Organizers want to write a proper message (like the e-mails that can be
sent to registrants or other event participants), with placeholders, a preview, and an easy way to reach everyone
registered for the event.

## The need

Replace the survey "Send links" dialog by the same kind of e-mail dialog used elsewhere in Indico to contact event
participants: sender selection, subject and rich-text body prefilled with a default text, placeholders, preview,
recipients (all event participants and/or extra addresses), BCC addresses and "send copy to me".

## Acceptance criteria

- On a survey's management page, a survey manager can open a "Contact participants"/e-mail dialog.
- The dialog is prefilled with the default survey invitation subject and body (in the event's language), lists the
  allowed sender addresses of the event, and lists the available placeholders with their descriptions: the event
  placeholders, the survey title and the survey link.
- The survey link placeholder `{survey_link}` is required in the body. It renders a link to the survey form; written as
  `{survey_link:<text>}` the link shows the given text instead of the full URL.
- The manager can preview the e-mail: placeholders are replaced in the subject and in the body.
- Recipients: the manager can choose to e-mail **all participants** of the event (everyone with a registration in the
  event) and/or give additional e-mail addresses. Each recipient gets their own e-mail. Duplicate addresses only get
  one e-mail. Extra BCC addresses can be given, and "send a copy to me" adds the manager in BCC.
- After sending, the manager is told how many e-mails were sent.
- Refused with a validation error (nothing is sent): a body without `{survey_link}`, an empty subject or body, a body
  containing relative links, invalid e-mail addresses, or a sender address that is not one of the event's allowed
  sender addresses.
- Only people who can manage the event's surveys can use the dialog and its endpoints; others are refused (403).
- The old "Send links" form endpoint is removed.

## Expected interface

All JSON, `POST`, for survey managers (others get 403):

- `POST /event/<event_id>/manage/surveys/<survey_id>/email/metadata` → `{"senders": [[email, name], ...],
  "subject": "...", "body": "...", "placeholders": [{"name": ..., "description": ..., ...}, ...]}`.
- `POST /event/<event_id>/manage/surveys/<survey_id>/email/preview` with `{"subject": ..., "body": ...}` →
  `{"subject": ..., "body": ...}` with the placeholders replaced.
- `POST /event/<event_id>/manage/surveys/<survey_id>/email/send` with `from_address`, `subject`, `body`,
  `bcc_addresses` (list), `copy_for_sender` (bool), `email_all_participants` (bool), `recipients_addresses` (list)
  → `{"count": <number of e-mails sent>}`; validation errors → HTTP 422.
- Placeholder names: `survey_link` (required; optional parameter = link text), `survey_title`, plus the event
  placeholders (`event_title`, `event_link`, ...).
