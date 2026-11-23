# About TextDrop

TextDrop is a small self-hosted service for sharing plain text and markdown snippets through short, easy-to-share URLs.

## How it works

1. Paste your text into the editor on the [home page](/).
2. Choose *Plain text* or *Markdown* mode.
3. Press **Save** and share the generated `/n/{id}` link.

Every note also has a raw view at `/n/{id}/text` that returns the original submission unchanged.

## Privacy

Notes are kept in memory only and disappear when the service restarts. Note pages are excluded from search engine crawling via `robots.txt`.

See the [formatting reference](/help/formatting) for supported markdown syntax.
