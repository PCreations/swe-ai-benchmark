# Show embedded images in email log entries, and log emails that are not tied to an event

## Context

Indico keeps a copy of every email it sends for an event in the event log ("Emails" realm), and when an email log
storage is configured (`EMAIL_LOG_STORAGE`) it also keeps the email's attachments. Many of our HTML emails embed
pictures (logos, QR codes...) as inline attachments referenced from the HTML with `cid:` links. When an event manager
opens such an email in the event log, or in the "resend email" dialog, the pictures are broken, because the browser
cannot resolve `cid:` links.

Separately, only emails related to an event can be logged today. Some emails are sent in relation to other objects
(for example an affiliation, whose log is the system log in the admin area) and we have no trace of them.

## Need

Managers reviewing logged emails should see them as the recipients saw them, embedded images included. Code sending an
email should be able to log it on the log of whatever object the email relates to, not only on an event.

## Acceptance criteria

- When an email is logged and its attachments are stored, each stored attachment that was embedded in the email
  (i.e. it had a Content-ID) remembers that Content-ID (without the surrounding `<` `>`).
- In the event log, an HTML email entry whose embedded images were stored displays those images: the `cid:` references
  in the displayed body point to a URL serving the stored image instead. The same applies to the original message
  shown in the "resend email" dialog, and an email re-sent from the log keeps its embedded images embedded.
- Stored email images can be fetched from the log they belong to:
  - event log: only by managers of the event;
  - category log: only by managers of the category;
  - system (admin) log: only by administrators;
  - user log: only by administrators.
  Users without the required access are refused (403). Asking for an attachment that does not exist, or that is not an
  image, gives a "not found" (404) error. Images are served inline with their content type.
- Sending an email can log it on any object that has a log (not only an event). Emails logged on an event keep going
  to the event's "Emails" realm. Emails logged on an object whose log is the system log (such as an affiliation)
  appear in the system log under a new "Emails" realm, with that object's usual log metadata (e.g. the affiliation id).
- Existing email logging for events (registration, papers, surveys, resending from the log...) keeps working.

## Expected interface

- `indico.core.notifications.send_email(email, obj=None, module=None, user=None, log_metadata=None, log_summary=None)`:
  the `event` argument is replaced by `obj`, the object on whose log the email is recorded (an event, an affiliation,
  ...). No `obj` means the email is not logged.
- `AppLogRealm.emails` (value `3`, title "Emails") in `indico.modules.logs.models.entries`.
- In a logged email's `data['stored_attachments']` items: new key `content_id` (only for attachments that had a
  Content-ID).
- `GET /event/<event_id>/manage/logs/email-attachment/<log_entry_id>/<attachment_id>`
- `GET /category/<category_id>/manage/logs/email-attachment/<log_entry_id>/<attachment_id>`
- `GET /admin/logs/email-attachment/<log_entry_id>/<attachment_id>`
- `GET /user/<user_id>/logs/email-attachment/<log_entry_id>/<attachment_id>` (and `/user/logs/email-attachment/...`)
- `<attachment_id>` is the position (0-based) of the attachment in the entry's `stored_attachments` list.
- The rendered entry (the `html` of each entry returned by `GET /event/<event_id>/manage/logs/api/logs`) shows the
  image through the URL above instead of `cid:...`.
