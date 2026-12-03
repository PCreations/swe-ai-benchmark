## Bug 1: Save button is disabled when the editor is opened from a default template
**Steps to reproduce**
1. Log in at /login/ as `admin` (password `qa-password-123`).
2. Open http://indico-qa.test:18110/event/1/manage/receipts/ (same on /category/1/manage/receipts/).
3. Click "Add new", then under "Start from a default template" choose "Receipt".
4. The editor opens at /event/1/manage/receipts/add/receipt, prefilled with "Receipt (v1)", filename `receipt`, HTML, CSS and YAML. Do not change anything.
5. Look at the "Save" button.

**Expected**
The ticket says choosing a default template opens the editor prefilled and "saving creates a normal template" of the event/category. Saving the prefilled default template as it is should be possible.

**Observed**
The "Save" button is greyed out and cannot be clicked. It only becomes enabled after some field is edited (for example the title). A user who just wants to create the ready-made receipt as it is cannot do so without first making a change.
