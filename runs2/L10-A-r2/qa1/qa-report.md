## Bug 1: "Add new" does not offer the default templates
**Steps to reproduce**
1. Log in as `admin` (password `qa-password-123`).
2. Open http://indico-qa.test:18110/event/1/manage/receipts/ (Document Templates of "Bench Conference 2027"). Do the same with http://indico-qa.test:18110/category/1/manage/receipts/.
3. Look at the "Add new" button (tooltip "Add a new blank receipt/certificate template") and click it.

**Expected**
The "add template" action offers the available default templates (here "Receipt") in addition to starting from a blank template. Choosing "Receipt" opens the editor prefilled with the default template (ticket, last acceptance criterion).

**Observed**
"Add new" is a plain link to `/event/1/manage/receipts/add` (or `/category/1/manage/receipts/add`). It opens an empty editor straight away. There is no choice and no mention of the "Receipt" default template anywhere on the page. The prefilled editor can only be reached by typing the URL `/event/1/manage/receipts/add/receipt` by hand.
