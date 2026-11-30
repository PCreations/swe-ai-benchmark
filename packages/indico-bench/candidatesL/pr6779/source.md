# PR #6779: Add user logs (#6779)
Merged 2025-03-21; Python app lines changed: 175; app lines: 183

## PR description
This PR is about adding `UserLogEntry` for logging events related to user records.

Highlights:
* The Logs menu is placed in User Profile side-menu and visible only for admins
* In this PR only the user creation is logged
* The user log records are deleted during user anonymization

## Screening notes
Need: Admins want a log for each user record (visible from the user profile, admins only), starting with user creation, deleted on anonymization.
Interface a test would need: ['UserLogEntry, UserLogRealm', 'User.log(...)', '/user/<id>/logs/', '/user/<id>/logs/api/logs']
