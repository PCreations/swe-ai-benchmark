# About TextDrop

TextDrop is a small, self-hosted text sharing service. Paste plain text or markdown, submit it, and get a short link you can share with anyone.

## How it works

- Every note is stored with a randomly generated short ID.
- Notes are served rendered at `/n/{id}` and raw at `/n/{id}/text`.
- Markdown notes get syntax highlighting, heading anchors and an optional table of contents.

## Privacy

Notes are not listed anywhere and crawlers are asked not to index them. Anyone with the link can read a note, so do not share secrets.

See [the formatting help](/help/formatting) for supported markdown syntax.
