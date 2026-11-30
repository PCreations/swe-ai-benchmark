# Access control lists for custom conference menu entries

## Context

Conference organizers can add their own entries (links and pages) to the conference menu. Today the only way to
restrict who sees such an entry is a "Visibility" choice with three fixed options: everyone, registered participants
(of any registration form) or speakers. That is too coarse. For example, an event with sponsored attendees wants a
page with the expense policy that only people registered through the "Sponsored attendees" registration form can see;
everyone else (other registrants, remote participants, the public) must not see it. Organizers also want to restrict
entries to specific people, groups or event roles.

## The need

Custom menu entries (links and pages) get the same kind of protection settings as other protected objects in Indico:
a protection mode (inherit the protection of their parent, or be protected) and, when protected, an access control
list. The fixed "Visibility" choice is replaced by these settings, and existing restrictions keep working.

## Acceptance criteria

- When adding or editing a custom link or page in the conference menu, a manager sees a **protection mode** setting
  with the choices "inheriting" and "protected" (no "public" mode for menu entries). When protected, they can fill an
  **access control list** with users, groups, event roles, category roles and registration forms, and can tick
  **"Grant speakers access"** to additionally let the event's speakers in. The old "Visibility" radio choice is gone.
- New entries are **inheriting** by default.
- An **inheriting** entry is accessible exactly to the people who can access its parent: the parent menu entry if
  it is nested under one, otherwise the event. E.g. if the event is protected, only people who can access the event
  can access the entry; nested under a protected entry, it follows that entry's list.
- A **protected** entry is accessible only to the people in its access control list (a listed user, a member of a
  listed group, event role or category role, a person registered through a listed registration form), plus the
  event's speakers if "Grant speakers access" is enabled. Event access alone does not give access to a protected
  entry. Indico administrators always have access.
- A protected custom page that the user cannot access is refused (HTTP 403) when opened directly, and the entry is not
  shown in the conference menu for that user.
- If the conference's default page (the page shown instead of the conference overview) is a page the current user
  cannot access, they get the normal conference overview instead of the page (and never the page's content).
- In the menu management screen, entries that are protected show a protection indicator.
- Existing menu entries are migrated: "everyone" becomes inheriting; "registered participants" becomes protected with
  every registration form of the event in the list; "speakers" becomes protected with "Grant speakers access" enabled.
- Users merged into another user keep their menu entry access; menu entry access lists are kept when exporting and
  importing an event.

## Expected interface

- Menu entry model (`MenuEntry`): `protection_mode` (`ProtectionMode.inheriting` / `ProtectionMode.protected`),
  `acl_entries` (set of `MenuEntryPrincipal` rows, each with `.principal`), `acl` (the set of principals),
  `speakers_can_access` (bool), `update_principal(principal, read_access=True)` and `can_access(user)`, as for other
  protected objects. The `access` column / `MenuEntryAccess` enum no longer exist.
- `MenuEntryPrincipal` model in `indico.modules.events.layout.models.principals`, table `events.menu_entry_principals`.
- Menu entry add/edit forms (`POST /event/<event_id>/manage/layout/menu/add?type=page|user_link` and
  `POST /event/<event_id>/manage/layout/menu/<menu_entry_id>/`): form fields `protection_mode`
  (`inheriting`/`protected`), `acl` (JSON list of principal identifiers such as `User:1`, `RegistrationForm:3`,
  `EventRole:2`) and `speakers_can_access`, in addition to the existing `title`, `is_enabled`, `new_tab`, `html` /
  `link_url`.
- Page display: `GET /event/<event_id>/page/<page_id>`; conference display: `GET /event/<event_id>/`.
