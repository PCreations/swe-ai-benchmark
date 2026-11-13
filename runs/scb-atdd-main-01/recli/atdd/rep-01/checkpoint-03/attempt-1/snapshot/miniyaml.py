"""Minimal YAML subset loader/dumper (block mappings, sequences, scalars,
JSON-style flow collections). Used so appctl has no third-party deps."""
import json
import re


class YamlError(Exception):
    pass


_INT_RE = re.compile(r"^[-+]?\d+$")
_FLOAT_RE = re.compile(r"^[-+]?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?$")


def _strip_comment(line):
    out = []
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _split_flow(body):
    items, depth, quote, cur = [], 0, None, []
    for ch in body:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            items.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    if "".join(cur).strip():
        items.append("".join(cur).strip())
    return items


def _find_colon(text):
    quote = None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == ":" and (i + 1 == len(text) or text[i + 1] in " \t"):
            return i
    return -1


def scalar(text):
    t = text.strip()
    if t == "" or t in ("~", "null", "Null", "NULL"):
        return None
    if t[0] in "[{":
        try:
            return json.loads(t)
        except ValueError:
            pass
        inner = t[1:-1]
        if t[0] == "[":
            return [scalar(x) for x in _split_flow(inner)]
        res = {}
        for part in _split_flow(inner):
            idx = _find_colon(part + " ")
            if idx < 0:
                res[scalar(part)] = None
            else:
                res[str(scalar(part[:idx]))] = scalar(part[idx + 1:])
        return res
    if t[0] == '"':
        try:
            return json.loads(t)
        except ValueError:
            return t.strip('"')
    if t[0] == "'":
        return t[1:-1].replace("''", "'")
    if t in ("true", "True", "TRUE", "yes", "Yes", "on"):
        return True
    if t in ("false", "False", "FALSE", "no", "No", "off"):
        return False
    if _INT_RE.match(t):
        return int(t)
    if _FLOAT_RE.match(t):
        return float(t)
    return t


def loads(text):
    stripped = text.strip()
    if not stripped:
        return None
    if stripped[0] in "[{":
        try:
            return json.loads(stripped)
        except ValueError:
            pass
    lines = []
    for raw in text.splitlines():
        if raw.strip() in ("---", "..."):
            continue
        line = _strip_comment(raw.replace("\t", "    "))
        if line.strip():
            lines.append((len(line) - len(line.lstrip(" ")), line.strip()))
    if not lines:
        return None
    pos = [0]

    def parse_block(indent):
        ind, content = lines[pos[0]]
        if content.startswith("- ") or content == "-":
            return parse_seq(ind)
        if _find_colon(content) >= 0:
            return parse_map(ind)
        pos[0] += 1
        return scalar(content)

    def parse_value(rest, parent_indent):
        if rest.strip():
            return scalar(rest)
        if pos[0] < len(lines) and (lines[pos[0]][0] > parent_indent or
                                   (lines[pos[0]][0] == parent_indent and
                                    lines[pos[0]][1].startswith("-"))):
            return parse_block(lines[pos[0]][0])
        return None

    def parse_map(indent):
        res = {}
        while pos[0] < len(lines):
            ind, content = lines[pos[0]]
            if ind < indent:
                break
            if ind > indent:
                raise YamlError(f"Unexpected indentation: {content}")
            if content.startswith("- "):
                break
            idx = _find_colon(content)
            if idx < 0:
                raise YamlError(f"Expected mapping entry: {content}")
            key = scalar(content[:idx])
            pos[0] += 1
            res[str(key) if key is not None else ""] = parse_value(content[idx + 1:], indent)
        return res

    def parse_seq(indent):
        res = []
        while pos[0] < len(lines):
            ind, content = lines[pos[0]]
            if ind != indent or not (content.startswith("- ") or content == "-"):
                break
            item = content[1:].strip()
            if not item:
                pos[0] += 1
                res.append(parse_value("", indent))
                continue
            if item[0] not in "[{'\"" and _find_colon(item) >= 0:
                # inline mapping start inside a sequence item
                lines[pos[0]] = (indent + 2, item)
                res.append(parse_map(indent + 2))
                continue
            pos[0] += 1
            res.append(scalar(item))
        return res

    result = parse_block(lines[0][0])
    if pos[0] < len(lines):
        raise YamlError(f"Unexpected content: {lines[pos[0]][1]}")
    return result


def _dump_scalar(v):
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    if (s == "" or s != s.strip() or re.search(r"[:#\[\]{},&*!|>'\"%@`]", s)
            or isinstance(scalar(s), (bool, int, float)) or scalar(s) is None):
        return json.dumps(s)
    return s


def dumps(data, indent=0):
    pad = " " * indent
    lines = []
    if isinstance(data, dict):
        if not data:
            return pad + "{}\n"
        for k, v in data.items():
            key = _dump_scalar(k)
            if isinstance(v, (dict, list)) and v:
                lines.append(f"{pad}{key}:\n" + dumps(v, indent + 2))
            elif isinstance(v, (dict, list)):
                lines.append(f"{pad}{key}: {'{}' if isinstance(v, dict) else '[]'}\n")
            else:
                lines.append(f"{pad}{key}: {_dump_scalar(v)}\n")
    elif isinstance(data, list):
        for v in data:
            if isinstance(v, (dict, list)) and v:
                lines.append(f"{pad}-\n" + dumps(v, indent + 2))
            elif isinstance(v, (dict, list)):
                lines.append(f"{pad}- {'{}' if isinstance(v, dict) else '[]'}\n")
            else:
                lines.append(f"{pad}- {_dump_scalar(v)}\n")
    else:
        lines.append(pad + _dump_scalar(data) + "\n")
    return "".join(lines)
