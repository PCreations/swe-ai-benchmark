## Bug 1: Conditional static text is not marked as conditional in the form setup
**Steps to reproduce**
1. Log in as `manager`, open Registration > "Participants" > form setup of "Bench Conference 2027" (event 1).
2. Add a section, and in it a checkbox field "F checkbox".
3. In the same section add a static text "Static" and, in its configuration, set "Show only if…" to "F checkbox" = checked (the save succeeds; the text view data contains showIfFieldId and showIfFieldValues).
4. Look at the form setup page (reload it if needed).

**Expected**
"In the form setup, conditional fields are visibly marked, and the fields they depend on are indicated." Static texts can be made conditional, so the "Static" text should carry the same marker as conditional fields.

**Observed**
Conditional fields (e.g. text fields) show an eye marker next to their title, and the condition checkbox shows the dependency marker. The conditional static text "Static" has no marker and looks identical to an unconditional static text. (The live behaviour on the registration form is correct; only the setup marking is missing.)

I could not exercise two criteria: deletion of uploaded files when a file field becomes hidden, and event export/import. I did not report anything on them.
