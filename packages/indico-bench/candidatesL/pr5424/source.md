# PR #5424: Generate tickets for accompanying persons (#5424)
Merged 2023-08-22; Python app lines changed: 164; app lines: 185

## PR description
This PR adds the ability to generate tickets for each for the registrants' accompanying persons, as well as some internal changes to support the [integration of accompanying persons and the CERN Access plugin](https://github.com/indico/indico-plugins-cern/pull/113).

The ticket generation can be configured in the registration form's ticket settings dialog:

![image](https://user-images.githubusercontent.com/27357203/182805530-508223d1-d46d-4832-9174-ee851526ef6d.png)


## Screening notes
Need: Organizers want tickets generated for each accompanying person of a registrant, configurable in the ticket settings.
Interface a test would need: ['RegistrationForm.tickets_for_accompanying_persons', 'designer placeholder data is_accompanying']
