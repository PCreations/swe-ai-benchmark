# PR #7338: Improve email logging (#7338)
Merged 2026-07-20; Python app lines changed: 224; app lines: 226

## PR description
This PR adds two improvements to the email logging mechanism:
- Allows `send_email` to log emails that are not linked to events, by providing an object `obj` instead.
- Displays embedded image attachments if present.

## Screening notes
Need: Admins and managers reviewing email log entries want to see images embedded in the email, and emails not linked to an event (e.g. to users/categories) should also be logged on the relevant object's log.
Interface a test would need: ['send_email(..., log_obj/obj)', '/event/<id>/manage/logs/email-attachment/<log_entry_id>/<attachment_id>', '/admin/logs/email-attachment/...', 'log entry data key for attachments']
