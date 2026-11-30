# PR #6088: Allow linking badge templates to regforms (#6088)
Merged 2024-03-15; Python app lines changed: 301; app lines: 374

## PR description
Something that has been asked many times before is the ability to reference regform fields in the badge designer.
Currently you can use any regform as a source when printing badges and the list of available placeholders is limited to personal data since every regform has them.

The idea is to essentially allow linking templates to a specific regform. Once linked, you would be able reference any field from the linked regform.

Once linked, you have all registration data placeholders available in the badge designer and you can print the badges.

When printing badges/tickets, you can only select the linked regform (if any). The equivalent is true when configuring default ticket template in regforms (TicketsForm) - you can only select unlinked templates, or templates which are linked to the given regform.

This is what the UI for linking looks like currently:
![image](https://github.com/indico/indico/assets/8739637/d385fbd0-15dd-44d3-89a4-5f50aaab3357)

For not currently linked templates, there is a 'plus' icon which opens dropdown where you can select to link a regform (same as when printing badges). To unlink, you click on the red 'X'.




## Screening notes
Need: Organizers want to link a badge/ticket template to a registration form so the designer can use that form's custom fields as placeholders, and printing only allows the linked form.
Interface a test would need: ['DesignerTemplate.registration_form', '/event/<id>/manage/designer/<template_id>/link/<reg_form_id>', '/event/<id>/manage/designer/<template_id>/unlink']
