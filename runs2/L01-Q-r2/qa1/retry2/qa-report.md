## Bug 1: Existing "speakers" menu entry is not restricted to speakers after migration
**Steps to reproduce**
1. Log in as `manager`, open http://indico-qa.test:18110/event/1/manage/layout/menu/ and click the edit icon of the seeded page "PSpeakers".
2. Observe the protection mode and "Grant speakers access" switch.
3. Log in as `carol` (not a speaker, not registered) and open the conference menu, or open /event/1/page/4-pspeakers. Do the same as `manager`.

**Expected**
The ticket says an existing entry that was limited to "speakers" becomes "protected" with "Grant speakers access" enabled. It should show a protection indicator in the menu management screen, and only speakers (and administrators) should see it.

**Observed**
"PSpeakers" is "Inheriting" with "Grant speakers access" off and an empty list. It has no protection indicator in the menu management screen. Carol and manager both see it in the menu and can open the page (HTTP 200). If this entry was meant to represent the pre-existing "speakers" visibility, the restriction was lost.
