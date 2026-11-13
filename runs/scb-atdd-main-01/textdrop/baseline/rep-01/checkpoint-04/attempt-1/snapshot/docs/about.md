# About TextDrop

TextDrop is a small, self-hosted text sharing service. Paste plain text or markdown, save it, and share the short link it gives you.

## How it works

- Every submission is stored under a randomly generated short ID.
- Notes are available as a rendered page at `/n/{id}` and as raw text at `/n/{id}/text`.
- Markdown notes get a title and preview extracted for link previews.

## Privacy

Notes are not listed or indexed anywhere. Anyone who has the link can read a note, so do not share secrets.

See the [formatting reference](/help/formatting) for supported markdown syntax.
