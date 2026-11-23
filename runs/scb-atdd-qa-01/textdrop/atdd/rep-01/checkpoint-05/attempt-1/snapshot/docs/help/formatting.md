# Markdown Formatting Reference

TextDrop renders markdown notes with a small, safe subset of markdown syntax.

## Headings

Start a line with one to six `#` characters followed by a space:

```
# Heading 1
## Heading 2
### Heading 3
```

The first heading of a note becomes its page title.

## Emphasis

- `*italic*` or `_italic_` renders as *italic*.
- `**bold**` or `__bold__` renders as **bold**.
- Wrap text in backticks to render it as inline `code`.

## Links

Write links as `[text](https://example.com)`. Only `http`, `https`, `mailto` and relative URLs are allowed.

## Lists

Start lines with `-`, `*` or `+` for bullet lists, or `1.` for numbered lists.

## Code blocks

Wrap code in lines of three backticks to create a preformatted block.

## Table of contents

Put `{{ toc }}` on its own line to insert a table of contents built from the note's headings.
