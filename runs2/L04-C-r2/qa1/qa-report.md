## Bug 1: Favorite users page still offers searching existing users to a regular user
**Steps to reproduce**
1. Instance runs with ALLOW_PUBLIC_USER_SEARCH = False. Log in as `alice` / `qa-password-123`.
2. Open /user/favorites/.
3. Click "Add Indico user".
**Expected** In places used by non-managers (favorite users), the interface no longer offers searching existing users (ticket, "In places used by non-managers").
**Observed** The "Select users" search dialog (Family name, Given name, Email address, Affiliation, "Exact matches only", Search) is still shown to alice.

## Bug 2: A regular user can search all users with the room booking token although the instance has no rooms
**Steps to reproduce**
1. Log in as `alice`. Note `GET /rooms/api/rooms` and `/rooms/api/locations` both return `[]` (no rooms exist).
2. `GET /rooms/api/user/` and read the `search_token` value.
3. `GET /user/search/?first_name=bob&token=<that token>`.
**Expected** Room booking users can search users only "as long as the instance has rooms". Without the token, alice gets 403 on `/user/search/?first_name=bob`.
**Observed** The request returns 200 with Bob Durand's full details (name, e-mail, affiliation), even though there are no rooms.
