# PR #6175: Add image field to document templates (#6175)
Merged 2024-02-16; Python app lines changed: 139; app lines: 354

## PR description
Depends on #6169
This PR adds an image field type to the document templates/receipts module.
This field type displays a widget which lets the user select an image from the event, including the logo.

Progress:
- [x] Add basic field
- [x] Render images on the template
- [x] Include images from the materials
- [x] Fix image formatting in the dropdown

## Screening notes
Need: Organizers want document templates to have an image parameter so they can pick an event image (logo or material) when generating documents.
Interface a test would need: ["template field type 'image'", '/event/<id>/manage/receipts/images', "identifier 'event://logo'"]
