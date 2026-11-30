# PR #5670: Introduce ACLs for menu entries (#5670)
Merged 2023-08-07; Python app lines changed: 200; app lines: 203

## PR description
Hey @ThiefMaster, I'd love to get some feedback on this approach, as it is turning out to be massively more complicated than I initially expected. There are still quite a few loose ends, but I want to see if I am going into the right direction.

**Is your feature request related to a problem? Please describe.**
We sometimes have sponsored attendees at our events. We'd like to show them a page in the sidebar with the expense policies. We don't want this page to be visible to everyone else.

**Describe the solution you'd like**
I'd like Menu Entries to have ACLs so I can restrict viewing the and their visibility in the menu to people who have registered using a specific form.

**Describe alternatives you've considered**
Right now, all we can do is send them the link to an unlisted page, or open up the expense policy page to everyone (non-sponsored attendees, random remote participants)

**Current Status**
I've hooked up UI using the permission list field and have taken a stab at the backend database. A few features are still missing:
* An explicit way to make it available to "Everyone" - I was thinking to either do so if the ACLs are empty, or add another token principal "Everyone" that needs to be explicitly added.
* Protection mode - I'll have to play around with this. I see a few ways protection modes could map to different scenarios, it could also be a way to avoid a specific "Everyone" principal.
* I've not yet managed to get saving settings to work due to some backref issues, it isn't finding the menu entry from the principal.
* Need to add a speakers button to the UI that uses the new principle.
* Probably makes sense to hook up event and category roles as well
* There are a few functions that need to be implemented for completeness, though I've not yet seen if they are used in this scenario.

Questions:
* Where I am struggling most is the database setup and fields. I've seen multiple ways to do this in the codebase (sqlalchemy schemas vs flask sqlalchemy), and there is no 1:1 comparison I can make. Am I missing anything substantial? Especially in the backrefs, I'm not sure when I need a db backref, a normal backref, and what properties I need to implement for a backref.
* I've given the speaker principal an id, which is the event id. I think we could do without and just make this a simple token principal, the event data being taken from context. Makes sense? I'd still need to have something in `SpeakerPrincipal` so that I can reference the event though.
* I'm using the`ProtectionMixin` since it provides many convenience functions. Is this the right path, or is it going overboard for a simple yes/no type of access?

Any other comments you might have are appreciated.

**Screenshots**
![image](https://user-images.githubusercontent.com/607198/218470698-54a01c95-9cb7-458b-a7de-7fb654a0ec0f.png)


## Screening notes
Need: Organizers want to restrict menu entries/pages to specific people, e.g. registrants of a given form, hiding them from everyone else.
Interface a test would need: ['MenuEntry.protection_mode / acl_entries (MenuEntryPrincipal)', 'MenuEntry.can_access(user)']
