# Allow administrators to restrict searching for Indico users

## Context

Any logged-in Indico user can currently search the whole user directory: user pickers in abstract submission,
material (attachment) protection, favorite users, the event registration form's e-mail check (which tells whether an
e-mail belongs to an existing Indico account and shows that person's name), etc. Some instances, especially public
ones with strong privacy requirements, do not want ordinary users to be able to enumerate the people who have an
account.

## The need

A server-wide setting lets the administrator restrict user search to people who have management rights in the
context where they search. With the default setting nothing changes.

## Acceptance criteria

- A new configuration setting `ALLOW_PUBLIC_USER_SEARCH` (in `indico.conf`), default `True`. It is documented with
  the other security settings, including the caveat that it is only effective if event creation (and unlisted event
  creation) is restricted to trusted users, since anyone who can create an event becomes a manager of it.
- With the default (`True`) everything behaves as today.
- With `ALLOW_PUBLIC_USER_SEARCH = False`:
  - **User search** (the API behind all user pickers) refuses (403) users who have no management rights in the
    context they search from. Users who can manage the event, contribution or session they are working on, or who can
    create events in the category they are working on, can still search; room booking users can still search for users
    (as long as the instance has rooms).
    The search dialogs in the web interface keep working for those users (pickers in event/category management, event
    roles, registration lists, editing management, "login as" for admins, room booking).
  - In places used by non-managers (abstract submission, attachment/folder protection set by non-managers, favorite
    users) the interface no longer offers searching existing users; people can still be entered by hand (name, e-mail)
    where that was already possible. The person e-mail check used by the abstract submission form is refused to users
    without abstract management rights.
  - **Registration e-mail check**: when a non-manager registering for an event enters the e-mail address of *another*
    existing Indico user, the check returns an error with conflict code `email-other-user-restricted` and does **not**
    reveal that user's name; the registration form shows a message that they cannot register with this e-mail
    address. Registering with this e-mail is refused on submission as well. Their own e-mail address, unknown e-mail
    addresses and all checks done by event managers in the registration management area behave as before.
  - In the admin page about unlisted events, a warning tells the admin when unlisted event creation is not restricted
    while public user search is disabled.
- `indico setup wizard` asks whether user search should be public and writes the setting accordingly.

## Expected interface

- Config: `ALLOW_PUBLIC_USER_SEARCH` (bool, default `True`), readable as `indico.core.config.config.ALLOW_PUBLIC_USER_SEARCH`.
- User search: `GET /user/search/` (existing; query parameters `first_name`, `last_name`, `email`, `affiliation`,
  `exact`, `external`, `favorites_first`), now also accepting a `token` query parameter.
- Search token: `GET /user/search/token` with one of the query parameters `event_id`, `category_id`,
  `contribution_id`, `session_id` → JSON `{"token": "<string>"}` when the current user can manage that event,
  contribution or session (or create events in that category); 403 otherwise. When public search is disabled, the
  user search accepts requests that carry a valid token of the current user.
- Registration e-mail check (existing): `GET /event/<event_id>/registrations/<reg_form_id>/check-email?email=...`
  returns `{"status": "error", "conflict": "email-other-user-restricted"}` in the restricted case above. The
  management variant `GET /event/<event_id>/manage/registration/<reg_form_id>/registrations/check-email` is
  unaffected.
- Room booking user info (`/rooms/api/user/`) includes a `search_token` key.
