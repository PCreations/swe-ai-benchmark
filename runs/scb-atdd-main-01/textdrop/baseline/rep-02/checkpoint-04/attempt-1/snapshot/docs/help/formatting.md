# Formatting Help

TextDrop supports a practical subset of markdown for notes submitted in markdown mode.

{{ toc 2 3 }}

## Headings

Start a line with one to six `#` characters. Each heading gets an anchor ID derived from its text.

## Emphasis

Use `*italic*` for *italic* and `**bold**` for **bold** text.

## Lists

- Unordered items start with `-` or `*`
1. Ordered items start with a number

## Links

Write `[text](https://example.com)` to create a link.

## Code

Inline code uses backticks: `code`. Fenced code blocks use three backticks and may name a language for highlighting:

```python
def hello():
    print("Hello, TextDrop!")
```

## Tables

| Syntax | Result |
|--------|--------|
| `*a*`  | *a*    |
| `**b**`| **b**  |

## Blockquotes

> Start a line with `>` to quote text.

## Table of contents

Place `{{ toc }}` on its own line to insert a table of contents. Restrict levels with `{{ toc 2 3 }}`.

## Raw HTML

Raw HTML is shown as literal text and is never executed.
