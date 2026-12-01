## Bug 1: Administrator cannot search users in "Login as..." dialog
**Steps to reproduce**
1. Log in as `admin` / `qa-password-123`.
2. Open the user menu at the top right ("A. Admin") and choose "Login as...".
3. In the "Select users" dialog enter family name "Durand" and click Search.

**Expected**
Administrators can still use the "login as" search dialog (ticket: "The search dialogs in the web interface keep working for those users (… "login as" for admins …)"). Bob Durand should be listed.
**Observed**
The search request (`GET /user/search/?last_name=Durand&favorites_first=true`) is refused with 403 and no result is shown.

## Bug 2: Administrator cannot search users from administration pages
**Steps to reproduce**
1. Log in as `admin`.
2. Go to Administration > Customisation > Unlisted events (/admin/unlisted-events/), switch "Enabled" on, and click "User" under "Authorised users" (or open /admin/admins and click "User").
3. In the dialog enter family name "Durand" and click Search.

**Expected**
The administrator can search users (the ticket only restricts users without management rights; a server administrator has them).
**Observed**
The search request is refused with 403 (`/user/search/?last_name=Durand&favorites_first=true`, no token sent) and no results are displayed. The same search done from an event management page (e.g. /event/1/manage/protection) works.
