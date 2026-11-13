# Markdown Formatting Reference

This page lists the markdown syntax supported by TextDrop when a note is saved in markdown mode.

{{toc 2 3}}

## Headings

Start a line with one to six `#` characters:

```
# Heading 1
## Heading 2
### Heading 3
```

The first heading of a note becomes its page title.

## Emphasis

- `*italic*` or `_italic_` renders as *italic*
- `**bold**` or `__bold__` renders as **bold**
- `` `code` `` renders as `code`

## Links and images

- `[text](https://example.com)` creates a link
- `![alt text](https://example.com/image.png)` embeds an image

## Lists

```
- unordered item
- another item

1. ordered item
2. another item
```

## Block quotes

```
> quoted text
```

## Code blocks

Wrap code in triple backticks, optionally followed by a language name for syntax highlighting:

```python
def hello():
    return "world"
```

## Tables

```
| Column A | Column B |
|----------|----------|
| value    | value    |
```

## Horizontal rules

A line containing `---` draws a horizontal rule.

## Table of contents

A line containing `{{toc}}` inserts a table of contents built from the note's headings. Use `{{toc 2 3}}` to limit it to heading levels 2 through 3.
