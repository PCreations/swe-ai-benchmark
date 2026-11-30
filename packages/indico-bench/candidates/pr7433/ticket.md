# Allow managers to override accommodation date range validation for registrations

### Is your feature request related to a problem? Please describe.

Event managers currently cannot set arrival or departure dates outside the configured date range of an accommodation field without temporarily modifying the form configuration. This creates a cumbersome workflow:

1. Adjust the allowed date range in the registration form
2. Edit the participant's data
3. Revert the date range to its original values

This approach is inefficient and introduces inconsistencies. Once the original date range is restored, the stored data may become invalid, which can lead to validation issues when making further edits to unrelated fields.

### Describe the solution you'd like

Allow event managers to explicitly bypass date range validation for accommodation-related fields when editing a registration.

This could be implemented as:

* An override mechanism available only to managers
* The date picker should still display the standard allowed range by default, but permit manual override when the option is enabled

Additionally:

* Registrations containing out-of-range values set by a manager should not trigger validation errors during subsequent edits
* The override should be limited to managers and not affect regular users

This aligns with existing manager-level capabilities, such as bypassing required fields or registration limits, while keeping the behavior explicit and controlled.

### Describe alternatives you've considered

The current workaround involves temporarily modifying the form configuration, which is error-prone and disrupts workflow. Another alternative would be to permanently widen the allowed date range, but this is not desirable as it weakens validation for regular users.

### Additional context

This feature is particularly relevant for events where participants may arrive earlier or leave later than the standard accommodation period. Ensuring that managers can record this information without compromising data integrity or workflow efficiency would improve usability significantly.

The solution should remain explicit in the UI to avoid confusion, especially since the default constraints are still meaningful for most cases.
