# About TextDrop

TextDrop is a small self-hosted service for sharing plain text and markdown notes through short links.

## How it works

Paste text into the editor on the [home page](/) and save it. Each note gets a short, randomly generated ID and is available at two addresses:

- `/n/{id}` shows the rendered note as an HTML page.
- `/n/{id}/text` returns the exact original text.

Notes submitted in markdown mode are rendered to HTML. See the [formatting reference](/help/formatting) for the supported syntax.

## Privacy

Notes are not listed anywhere. Anyone who has a note's link can read it, so do not share sensitive information.
