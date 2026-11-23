# Markdown Formatting Reference

TextDrop supports a practical subset of markdown for notes submitted in markdown mode.

## Headings

Start a line with one to six `#` characters:

```
# Heading 1
## Heading 2
### Heading 3
```

## Emphasis

Use `*italic*` or `_italic_` for *italic*, `**bold**` for **bold**, and `~~strike~~` for ~~strikethrough~~.

## Links and images

Write links as `[text](https://example.com)` and images as `![alt](https://example.com/image.png)`.

## Lists

- Unordered lists start with `-`, `*` or `+`
- Ordered lists start with a number followed by `.` or `)`

1. First
2. Second

## Code

Inline code uses backticks: `code`. Fenced code blocks use three backticks or tildes, optionally followed by a language name for syntax highlighting:

```python
def hello():
    print("hello")
```

## Blockquotes

> Start lines with `>` to quote text.

## Tables

| Syntax | Result |
|--------|--------|
| `**bold**` | **bold** |
| `*italic*` | *italic* |

## Horizontal rules

Three or more `-`, `*` or `_` on a line produce a rule:

---

## Table of contents

Place `{{toc}}` on its own line to insert a table of contents built from the document's headings.
