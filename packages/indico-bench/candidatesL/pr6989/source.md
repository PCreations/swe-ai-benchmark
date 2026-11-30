# PR #6989: Add custom event reminders (#6989)
Merged 2025-08-08; Python app lines changed: 199; app lines: 587

## PR description
This PR is about further improvements on event reminders
* Add WYSIWYG editor for reminder note (and transforms reminder emails to HTML while keeping the text-based one)
* Introduce custom reminder (with completely customizable subject and email body content)

Implementation details:
I followed your advise regarding using `RenderModeMixin` for the message field. Old reminders got the `RenderMode.plain_text` and new reminders gets `RenderMode.html`. The migration doesn't translate existing `text/plain` reminders to `text/html`. So at the end there are 3 types of reminder:
- Legacy reminder -> text/plain email format only
- Standard reminder -> both text/html and text/plain email format
- Custom reminder -> text/html email format only

In fact, the newly introduced `ReminderType` enum is only standard or customized. I didn't want to embed the legacy one.


## Screening notes
Need: Event managers want to write reminder notes with rich text (HTML emails) and to create fully custom reminders with their own subject and body instead of the standard template.
Interface a test would need: ['EventReminder.reminder_type (ReminderType.standard/custom)', 'EventReminder.subject', 'EventReminder.render_mode / message', 'reminder edit form fields']
