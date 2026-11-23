# About TextDrop

TextDrop is a small, self-hosted text sharing service. Paste plain text or markdown, save it, and share the short URL that comes back.

## How it works

- Submit text from the editor at [the home page](/) or by posting to `/submit`.
- Each note receives a short, random ID and is served at `/n/{id}`.
- The raw text of every note is available at `/n/{id}/text`.
- Markdown notes are rendered to HTML with headings, lists, tables, code highlighting and more.

## Privacy

Notes are not listed anywhere and are excluded from search engine crawling via `robots.txt`. Anyone with the link can read a note, so do not share secrets.

See the [formatting reference](/help/formatting) for supported markdown syntax.
