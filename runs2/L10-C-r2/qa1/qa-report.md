## Bug 1: Prefilled default template cannot be saved unless something is edited first
**Steps to reproduce** (from the seeded state)
1. Log in as `admin` (password `qa-password-123`).
2. Open http://indico-qa.test:18110/event/1/manage/receipts/ .
3. Click the arrow next to "Add new" and choose "Receipt (v1)". The editor opens at /event/1/manage/receipts/add/receipt, prefilled with title "Receipt (v1)", filename "receipt", and the HTML, CSS and YAML.
4. Without changing anything, look at the "Save" button.
**Expected** The ticket says choosing a default template opens the editor prefilled and "saving creates a normal template of that event/category". I expected to be able to save the prefilled template as it is.
**Observed** The "Save" button is greyed out and disabled, so the template can't be saved. It only becomes usable after I change a field, for example the title. I saw the same on the category page /category/1/manage/receipts/add/receipt.
