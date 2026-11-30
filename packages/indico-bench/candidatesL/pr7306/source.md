# PR #7306: Add reg checkin + moderation permissions (#7306)
Merged 2026-03-18; Python app lines changed: 88; app lines: 837

## PR description
This PR adds two new granular management permissions for events: **Registration (check-in only)** and **Registration (moderation only)**.

The existing `registration` permission (now labeled **Registration (everything)**) retains full access. The new permissions provide narrower scopes for users who only need to perform specific tasks:

- **Registration (check-in only)** (`registration_checkin`): view registration lists and toggle check-in status (individual and bulk), intended for staff at the door.
- **Registration (moderation only)** (`registration_moderation`): view registration lists and approve/reject/reset/withdraw registrations, intended for reviewers who should not configure forms.

Both permissions are user-selectable in the event protection UI and appear grouped together. Form configuration endpoints (fields, sections, privacy, tickets, tags, invitations) remain restricted to the full `registration` permission.

Users with limited permissions see a reduced management UI that only shows the actions they can actually perform. The participants page redirects to the registrations list for non-full-permission users, and all management-only elements (payments, modify, logs, tags, import/export) are hidden accordingly.

### Check-in only
![Check-in only view](https://github.com/moliholy/indico/releases/download/screenshots-temp/screenshot-2.png)

### Moderation only
![Moderation view](https://github.com/moliholy/indico/releases/download/screenshots-temp/screenshot-3.png)

### Both moderation and check-in
![Both permissions view](https://github.com/moliholy/indico/releases/download/screenshots-temp/screenshot-4.png)

### Regform list (limited permissions)
![Regform list limited view](https://github.com/moliholy/indico/releases/download/screenshots-temp/screenshot-1.png)

## Screening notes
Need: Event managers want to grant narrower registration permissions: check-in only (view lists, toggle check-in) for door staff, and moderation only (approve/reject/withdraw) for reviewers, without giving full form configuration access.
Interface a test would need: ['permission names registration_checkin, registration_moderation', 'check-in API and reglist endpoints access (403/200)']
