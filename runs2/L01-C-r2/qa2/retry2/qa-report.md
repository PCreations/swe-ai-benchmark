## Bug 1: Migrated "speakers" menu entry does not grant speakers access
**Steps to reproduce**
1. Log in as `manager`, open Event management > Layout > Menu of "Bench Conference 2027" and click Edit on the page entry "PSpeak" (already protected, as the migrated "speakers only" entry).
2. Note the protection mode is "Protected", the access control list is empty and "Grant speakers access" is NOT ticked.
3. Log out, log in as `carol` (Carol Petit, the speaker of contribution C1) and open http://indico-qa.test:18110/event/1/page/5-pspeak.

**Expected** An entry that was restricted to speakers is migrated to protected with "Grant speakers access" enabled, so the speaker (Carol) can open it.
**Observed** "Grant speakers access" is unticked and the ACL is empty. Carol (the only speaker) gets HTTP 403 on the page and "PSpeak" is not shown in her menu. Only admin/manager can open it.

## Bug 2: Alice and Carol get access to protected entries they are not entitled to
**Steps to reproduce**
1. Log in as `manager`; in the menu management add a page "T_user" with protection mode "Protected" and ACL containing only Carol Petit (User:5). Add another page "T_form1" with Protected and ACL only the registration form "Participants". Add a page "T_spk" Protected, empty ACL, "Grant speakers access" ticked. Add a page "T_role" Protected with ACL only the event role "Helpers" (Carol is its only member).
2. Log in as `alice` (registered only in "Participants", not a speaker, not in the role) and open each page directly (`/event/1/page/<id>-...`) and look at the menu.
3. Log in as `carol` (not registered in any form; speaker and Helpers member) and open "T_form1".

**Expected**
- Alice must get 403 on T_user, T_role (not listed, not in role) and T_spk (not a speaker), and not see them in the menu. Only Carol is entitled to T_user/T_role/T_spk.
- Carol must get 403 on T_form1, since she is not registered through "Participants" (and the ACL contains only that form). Likewise on "PPart" (list = Participants + Sponsored attendees forms) and she should not see it.
**Observed**
- Alice gets 200 on T_user, T_role and T_spk and sees them in the conference menu. She is also able to open the seeded "PEmpty" (ACL: Carol only), which is shown in her menu.
- Carol gets 200 on T_form1 and on the seeded "PPart" and sees them in her menu, although she has no registration.
- In both cases the other users (bob) are correctly refused, and a protected entry with an empty ACL is refused to both.
