# Ready-made default receipt template for document templates

## Context

Indico's "Document templates" (event and category management) let organizers write HTML/CSS/YAML templates to
generate PDF documents such as receipts for registrants. Today every organizer has to write such a template from
scratch, which most of them cannot do. We want to ship a ready-made receipt that anyone can start from, and be able to
ship more default templates (e.g. a certificate of attendance) later in the same way.

## Need

Organizers who may manage document templates want to pick a built-in default template and create their own template
from it, then adapt it like any other template.

## Acceptance criteria

- Indico ships a set of default document templates as files inside the application (no database data, no migration).
  Each default template has a short name (used in URLs), a title, a version number, a default filename, and the HTML,
  CSS and YAML metadata of the template.
- Indico ships at least the default template named `receipt`: title "Receipt", version 1, default filename `receipt`.
  It produces a receipt for a registration showing:
  - the event title, its date(s), and the venue (overridable by a custom field), optionally the event URL;
  - an optional logo;
  - the organizer address, and the participant's first and last name with their address (or an override text), and
    optionally their affiliation;
  - a receipt number (automatic, or a custom value) and the date;
  - the registration fee (with an optional fee category) and every paid registration item with its price, the total
    price formatted in the registration currency, and the amount paid when an online payment was made.
  Organizer-provided values (organizer address, participant address override, venue, fee category, receipt number,
  logo, "add event URL", "add registrant affiliation") are custom fields declared in the template's YAML metadata.
  The template must render with Indico's template preview data.
- Users who may manage document templates (administrators and the users authorized in the document templates admin
  settings) can fetch a default template by name. Its title then includes the version: "Receipt (v1)". Other users
  are refused (403), anonymous users cannot fetch it, and an unknown name gives a "not found" (404) error.
- In the document templates management page of an event or category, the "add template" action offers the available
  default templates (besides starting from a blank template). Choosing one opens the template editor prefilled with the
  default template's title, filename, HTML, CSS and YAML; saving creates a normal template of that event/category,
  which can then be edited, cloned or deleted as usual.

## Expected interface

- `GET /receipts/default-templates/<template_name>`: JSON with keys `title` (e.g. `"Receipt (v1)"`),
  `default_filename`, `html`, `css` and `yaml` (the metadata as YAML text), i.e. the same shape as the data accepted
  by the existing "add template" endpoint.
- Default template name: `receipt`.
- `GET /event/<event_id>/manage/receipts/add/<template_name>` and
  `GET /category/<category_id>/manage/receipts/add/<template_name>`: management page opening the editor prefilled with
  that default template.
- Existing: `POST /event/<event_id>/manage/receipts/add` (JSON `title`, `default_filename`, `html`, `css`, `yaml`).
