# PR #6877: Support more precise reminders for participants (#6877)
Merged 2025-07-09; Python app lines changed: 158; app lines: 158

## PR description
This PR is about improving event reminders:
* Allow to send reminders only to participants belong to selected registration forms
* Allow to send reminders only to participants with specific tags
* ~~WYSIWYG editor for note~~

## Screening notes
Need: Event managers want to send reminders only to participants of selected registration forms or with specific registration tags.
Interface a test would need: ['EventReminder.forms', 'EventReminder.tags', 'EventReminder.all_tags', 'reminder form fields']
