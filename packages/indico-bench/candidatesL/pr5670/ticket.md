# Access control lists for custom conference menu entries

## Context

Conference organizers can add their own entries (custom pages and custom links) to the conference menu. Today each
such entry only has a "Visibility" choice: *Everyone*, *Registered participants* or *Speakers*. That is too coarse.
For example, some events have sponsored attendees who registered with a dedicated registration form; the organizers
want a page with the expense policy in the menu that only those attendees (and the organizers) can see. Today they
can only send the link to an unlisted page around, or open the page to everyone.

## The need

Custom menu entries should be protected the same way other Indico objects are (events, contributions, attachments,
...): with a protection mode and an access control list, plus an option to also let speakers in.

## Acceptance criteria

- When adding or editing a custom page or custom link in the conference menu, the manager no longer sees the
  "Visibility" radio buttons. Instead they see the usual **protection mode** choice (inheriting / public / protected),
  and, when "protected" is selected, an **access control list** and a switch **"Grant speakers access"**.
- The access control list accepts users, groups, event roles, category roles and registration forms (i.e. "everyone
  who registered with this form").
- An **inheriting** entry is accessible exactly to those who can access its parent: the parent menu entry for a nested
  entry, otherwise the event. For example, in a public event an inheriting entry is visible to everyone; when the
  event is protected, only people who can access the event can see the entry.
- A **protected** entry is accessible only to:
  - the principals in its access control list (a user listed directly, a member of a listed group, event role or
    category role, or a user with a registration in a listed registration form);
  - speakers of the event (speakers of a contribution or subcontribution), if "Grant speakers access" is enabled;
  - event managers.
  Having access to the event is *not* enough to see a protected entry.
- A **public** entry is accessible to everyone.
- Menu entries the current user cannot access are not shown in the conference menu, and opening a custom page the user
  cannot access is refused (access denied), as today with the old visibility setting.
- If the event's default page (the page shown instead of the conference overview) is a page the current user cannot
  access, the user gets the normal conference overview instead of an error.
- In the menu management screen, entries that are protected are marked with a shield icon.
- Existing entries are migrated without changing who can see them:
  - *Everyone* → inheriting, nobody in the ACL;
  - *Registered participants* → protected, with every (non-deleted) registration form of the event in the ACL;
  - *Speakers* → protected, with "Grant speakers access" enabled.
- When two user accounts are merged, ACL entries of menu entries pointing to the merged account are moved to the
  remaining account.
- Event export/import (cloning an event to another server) keeps menu entry ACL entries for users, event roles and
  registration forms.

## Expected interface

- `indico.modules.events.layout.models.menu.MenuEntry` (custom menu entries) supports Indico's standard protection
  API:
  - `protection_mode` (`indico.core.db.sqlalchemy.protection.ProtectionMode`; default `inheriting`);
  - `acl_entries`: a **set** of ACL entry objects (`MenuEntryPrincipal`, table `events.menu_entry_principals`,
    with a `menu_entry` back-reference), and `acl`, the set of principals;
  - `update_principal(principal, read_access=True)` returning the ACL entry, as for events;
  - `can_access(user)`;
  - `speakers_can_access`: boolean column, default `False`.
- The old `MenuEntryAccess` enum and the `access` column of menu entries are removed.
- Menu entry form fields: `protection_mode`, `acl`, `speakers_can_access`.
