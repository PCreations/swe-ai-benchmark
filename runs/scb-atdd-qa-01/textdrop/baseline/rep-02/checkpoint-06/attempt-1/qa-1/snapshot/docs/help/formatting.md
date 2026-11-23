# Markdown Formatting Reference

TextDrop supports a practical subset of markdown for notes submitted in *Markdown* mode.

## Headings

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
- `![alt](https://example.com/image.png)` embeds an image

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

Fence code with three backticks and optionally name the language for syntax highlighting:

```python
def hello():
    return "world"
```

## Tables

| Syntax | Result |
|--------|--------|
| `*a*`  | *a*    |
| `**b**`| **b**  |

## Horizontal rules

Use `---` on a line of its own.
