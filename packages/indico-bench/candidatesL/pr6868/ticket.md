# Application-wide log of administrative actions

## Context

Indico keeps logs for events, categories and users, but nothing records what happens at the level of the whole
instance. When something changes in the server administration (somebody became an admin, the terms of service or the
global announcement were changed), admins have no way to find out who did it and when, short of digging in the
server log files.

## The need

Add an application-level log, shown in the Administration area with the same log viewer as event/category logs,
and record the most important administrative changes in it.

## Acceptance criteria

- A new **Logs** entry in the Administration side menu (only for admins) opens the application log, using the same
  log viewer (filters by realm, text search, pagination, details of each entry) as the event and category logs.
- The application log has two realms: **System** and **Admin**.
- Only Indico administrators can see the application log page and its data; other users are refused (403).
- The following actions create entries in the *Admin* realm, with the admin who performed them as the author:
  - granting admin privileges to a user (positive entry; the summary names the user who became admin; the details
    include the IP address and the user ID) and revoking them (negative entry, same details); this is in addition to
    the existing entries in the affected user's own log;
  - changing the global announcement (change entry, module "Announcement", with the old and new values of the changed
    settings, i.e. enabled flag and message);
  - changing the legal settings (disclaimers, terms of service and privacy policy texts/URLs, "require accepting
    terms", terms effective date) (change entry, module "Legal", with the old and new values of the changed settings;
    the summary says what was updated, e.g. "ToS URL updated" when only one setting changed).
- Other parts of Indico (and plugins) can add entries to the application log from their own code.
- Existing event, category and user logs are unaffected.

## Expected interface

- Model `AppLogEntry` (importable from `indico.modules.logs`), stored in the `indico` schema, with the same columns as
  the other log entries (`logged_dt`, `user`, `realm`, `kind`, `module`, `type`, `summary`, `data`, `meta`).
- `AppLogEntry.log(realm, kind, module, summary, user=None, type_='simple', data=None, meta=None)` creates (and adds
  to the session) an entry and returns it.
- Enum `AppLogRealm` (importable from `indico.modules.logs`) with members `system` and `admin`; entry kinds use the
  existing `LogKind`.
- Module names used for the entries above: `Admins`, `Announcement`, `Legal`.
- Pages / API (admins only): `GET /admin/logs/` (log page) and `GET /admin/logs/api/logs` (same query parameters
  and JSON format as the event/category log APIs, e.g. `filters=admin&filters=system` for the realms).
