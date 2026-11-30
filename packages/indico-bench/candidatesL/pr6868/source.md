# PR #6868: Add app logs (#6868)
Merged 2025-07-11; Python app lines changed: 193; app lines: 197

## PR description
This PR is about adding `AppLogEntry` for logging events related to system/admin features.

Highlights:

* Usage: ~~`current_app.log(...)`~~
   * I have to admit I don't really like how `log()` is attached to the `app` but I thought it's still better than a separate function.
   * changed to `AppLogEntry.log(...)`
* The Logs menu is placed in Administration side-menu
* In this PR only the admin user changes are logged
  * also logging changes to the legal settings and global announcements now

## Screening notes
Need: Admins want an instance-wide log of administrative actions (admin flag changes, legal settings, global announcement changes) viewable from the admin area.
Interface a test would need: ['AppLogEntry, AppLogRealm', '/admin/logs/', '/admin/logs/api/logs']
