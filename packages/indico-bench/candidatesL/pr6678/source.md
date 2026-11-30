# PR #6678: Implement conditional registration form fields (#6678)
Merged 2025-06-11; Python app lines changed: 506; app lines: 953

## PR description
Closes #1227.

# Description

This PR allows fields in registration forms to specify both ID and values of sibling fields that control whether the field must be showed or not. Particularly, it adds `show_if_id` and `show_if_value` to the payload, and the server stores such information, which later on used in the frontend to either display or hide the field.

# Demo

https://github.com/user-attachments/assets/e45e4bef-0f58-4301-aa1a-7aab377585db

# TODOs

- Handle the deletion of fields so that hidden fields are displayed again.
- Handle more input types (e.g., single-choice).


## Linked issue #1227: Conditional fields
It's a somewhat commonly requested feature to have certain fields (or sections?) in the registration form displayed only when certain other fields are selected (or have a particular value).

For example, you may be able to select between "speaker" and "participant" in a single-choice dropdown field, and depending on what you selected, only fields related to the selected role are shown. Another usecase could be selecting an "Apply for financial aid" checkbox when registering for a conference, which would then show additional (and possibly required) fields to provide more details.

On a more abstract level, this should be implemented in the following way:

- Each registration form field has a new setting in its configuration dialog, where you can select *one* other field (e.g. using a dropdown) from the same registration form. Once you selected that field, depending on its type, you can choose which values of that field are needed to enable the current field. In case of a checkbox this would be "checked" or "not checked" (selecting both does not make much sense, but maybe it's not necessary to prohibit that), in case of a choice field any of its choices it would list any of its choices.
- The form logic (on the React side) takes this into account and hides fields as needed
- The form validation logic (on the React side) ignores validation errors from inactive fields, and also does not send data for such fields during submission (TBD: what to do when editing a registration and there's already data - keep it or remove it?)
- On the backend, this needs to be enforced as well
- Unit tests should be added, in particular on the backend, if there are edge cases or other cases where bugs / unexpected behavior are likely

---

``` yaml
# Original ticket imported from Trac below:
```

Would it be difficult to add a capability for conditional fields in the registration form?

For instance, 
- if we check a box or select a radio button --> show other fields
- even more, if we select a given country --> show extra fields (VISA requirement) [Requested by Jochen Thaeder for QM2014]

As well, a field could trigger to show/hide a different section.


## Screening notes
Need: Organizers want registration form fields shown only when another field (checkbox/yes-no/choice) has a given value, and hidden fields must not be required or stored.
Interface a test would need: ['field config keys show_if_id, show_if_values', 'regform field management API', 'registration submission validation']
