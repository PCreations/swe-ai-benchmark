## Bug 1: Save button disabled on the prefilled default-template editor until something is edited
**Steps to reproduce**
1. Log in as `admin` (password `qa-password-123`).
2. Open http://indico-qa.test:18110/event/1/manage/receipts/ and click "Add new", then "Receipt" under "DEFAULT TEMPLATES".
3. The editor opens at /event/1/manage/receipts/add/receipt, prefilled with title "Receipt (v1)", filename "receipt", and the HTML, CSS and YAML.
4. Without changing anything, try to click "Save".

**Expected**
The prefilled template can be saved straight away, creating a normal template of the event ("Choosing one opens the template editor prefilled … saving creates a normal template").

**Observed**
The "Save" button is greyed out and disabled. It only becomes usable after changing a field (for example the title). The same happens on the category page (/category/1/manage/receipts/add/receipt).
