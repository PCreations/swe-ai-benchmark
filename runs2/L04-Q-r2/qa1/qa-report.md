## Bug 1: Event manager's user picker is refused (403) in event protection
**Steps to reproduce**
1. Log in as `manager` / `qa-password-123`.
2. Open http://indico-qa.test:18110/event/1/manage/protection.
3. Click "User" (add a permission entry for a user).
4. In the "Select users" dialog, enter Family name "Durand" and click Search.

**Expected**
A manager of the event can still search for users with the picker (ticket: users who can manage the event keep search; pickers in event management keep working).

**Observed**
`GET /user/search/?last_name=Durand&favorites_first=true` returns 403 and the dialog shows "Access Denied – You are not allowed to search for users." The same account does get a token from `/user/search/token?event_id=1`, and a search that carries it works, but the picker doesn't send it.

## Bug 2: Favorite users page still offers searching existing users to a regular user
**Steps to reproduce**
1. Log in as `alice` / `qa-password-123`.
2. Open http://indico-qa.test:18110/user/favorites.
3. Click "Add Indico user".

**Expected**
For non-managers, the favorite users interface no longer offers searching existing users (ticket: "In places used by non-managers (… favorite users) the interface no longer offers searching existing users").

**Observed**
The usual "Select users" search dialog (Family name, Given name, Email address, Affiliation, Search) opens, so the search is still offered. It is refused by the server with 403.

## Bug 3: Registration form message for another user's e-mail does not say the user cannot register with it
**Steps to reproduce**
1. Log in as `alice`.
2. Open http://indico-qa.test:18110/event/1/registrations/1/.
3. Change the Email Address to `bob@example.org` and leave the field.

**Expected**
The form shows a message saying they cannot register with this e-mail address (ticket, registration e-mail check).

**Observed**
The check returns `{"status":"error","conflict":"email-other-user-restricted"}`. The form displays "The registration will not be associated with any Indico account." under the field, and again as a validation error on submission. Nothing says the address cannot be used. This text is misleading, because registering is in fact refused.
