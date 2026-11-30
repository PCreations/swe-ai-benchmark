# Portuguese date format renders "dde" instead of "de"

When using the Portuguese locale, some event dates are displayed incorrectly with "dde" instead of "de".

For example:

30 dde jun.

instead of:

30 de jun.

This issue appears in the event list view and affects the Portuguese translation/locale formatting.

To Reproduce
Set the interface language to Portuguese.
Navigate to a category containing events (e.g. Public Category).
View the event list.
Observe the displayed dates.

While investigating the issue, I checked the file:  translations/pt_BR/LC_MESSAGES/messages-all.po and could not find any translation string containing "dde" or a date format that would generate this output.

[screenshot not available]
