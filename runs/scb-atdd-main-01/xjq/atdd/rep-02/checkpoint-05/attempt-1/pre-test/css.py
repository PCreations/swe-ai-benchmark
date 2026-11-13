"""Minimal CSS selector -> XPath 1.0 translator with a custom ``::text`` pseudo-element."""
import re

__all__ = ["CSSError", "translate"]

DIRECT = "direct"
DESCENDANT = "descendant"

_IDENT = re.compile(r"-?(?:[A-Za-z_]|[^\x00-\x7f]|\\.)(?:[\w\-]|[^\x00-\x7f]|\\.)*")
_NTH = re.compile(r"^\s*(?:(odd)|(even)|([+-]?\d*)n\s*(?:([+-])\s*(\d+))?|([+-]?\d+))\s*$", re.I)


class CSSError(ValueError):
    pass


def _literal(s):
    if "'" not in s:
        return f"'{s}'"
    if '"' not in s:
        return f'"{s}"'
    parts = s.split("'")
    return "concat(" + ", \"'\", ".join(f"'{p}'" for p in parts) + ")"


def _unescape(s):
    return re.sub(r"\\(.)", r"\1", s)


class _Parser:
    def __init__(self, text):
        self.s = text
        self.i = 0

    # -- helpers -------------------------------------------------------
    def peek(self, n=1):
        return self.s[self.i:self.i + n]

    def eof(self):
        return self.i >= len(self.s)

    def skip_ws(self):
        start = self.i
        while not self.eof() and self.s[self.i] in " \t\r\n\f":
            self.i += 1
        return self.i > start

    def error(self, msg):
        raise CSSError(f"{msg} at position {self.i} in {self.s!r}")

    def ident(self):
        m = _IDENT.match(self.s, self.i)
        if not m:
            self.error("expected identifier")
        self.i = m.end()
        return _unescape(m.group(0))

    def string(self):
        q = self.s[self.i]
        j = self.i + 1
        buf = []
        while j < len(self.s) and self.s[j] != q:
            if self.s[j] == "\\" and j + 1 < len(self.s):
                j += 1
            buf.append(self.s[j])
            j += 1
        if j >= len(self.s):
            self.error("unterminated string")
        self.i = j + 1
        return "".join(buf)

    # -- grammar -------------------------------------------------------
    def parse_group(self):
        """Return list of (xpath, text_mode) for each comma-separated selector."""
        out = [self.parse_selector()]
        while not self.eof():
            if self.peek() != ",":
                self.error("unexpected character")
            self.i += 1
            out.append(self.parse_selector())
        return out

    def parse_selector(self):
        self.skip_ws()
        xpath = None
        mode = None
        combinator = None
        while True:
            if self.peek(2) == "::":
                mode = self.pseudo_element()
                if xpath is None:
                    xpath = "descendant-or-self::*"
                    mode = DIRECT if mode else mode
                elif combinator == " ":
                    mode = DESCENDANT
                elif combinator is not None:
                    self.error("pseudo-element after combinator")
                self.skip_ws()
                if not self.eof() and self.peek() != ",":
                    self.error("pseudo-element must end the selector")
                break
            step = self.compound()
            if step is None:
                self.error("expected selector")
            if xpath is None:
                if combinator not in (None, " "):
                    self.error("selector cannot start with a combinator")
                xpath = "descendant-or-self::" + step[0] + step[1]
            elif combinator == " ":
                xpath += "/descendant::" + step[0] + step[1]
            elif combinator == ">":
                xpath += "/child::" + step[0] + step[1]
            elif combinator == "~":
                xpath += "/following-sibling::" + step[0] + step[1]
            elif combinator == "+":
                cond = "" if step[0] == "*" else f"[self::{step[0]}]"
                xpath += "/following-sibling::*[1]" + cond + step[1]
            combinator = None
            # direct pseudo-element immediately following compound
            if self.peek(2) == "::":
                self.pseudo_element()
                mode = DIRECT
                self.skip_ws()
                if not self.eof() and self.peek() != ",":
                    self.error("pseudo-element must end the selector")
                break
            ws = self.skip_ws()
            if self.eof() or self.peek() == ",":
                break
            c = self.peek()
            if c in ">+~":
                self.i += 1
                self.skip_ws()
                combinator = c
                if self.eof() or self.peek() in ",":
                    self.error("dangling combinator")
            elif ws:
                combinator = " "
            else:
                self.error("unexpected character")
        if xpath is None:
            self.error("empty selector")
        return xpath, mode

    def pseudo_element(self):
        self.i += 2
        name = self.ident().lower()
        if name != "text":
            self.error(f"unsupported pseudo-element ::{name}")
        return DIRECT

    def compound(self, allow_negation=True):
        """Return (node_test, predicates) or None if nothing parsed."""
        start = self.i
        tag = "*"
        preds = []
        if self.peek() == "*":
            self.i += 1
        elif _IDENT.match(self.s, self.i):
            tag = self.ident()
            if not re.fullmatch(r"[A-Za-z_][\w\-.]*", tag):
                self.error("unsupported element name")
        while not self.eof():
            c = self.peek()
            if c == "#":
                self.i += 1
                preds.append(f"@id = {_literal(self.ident())}")
            elif c == ".":
                self.i += 1
                cls = self.ident()
                preds.append(f"contains(concat(' ', normalize-space(@class), ' '), {_literal(' ' + cls + ' ')})")
            elif c == "[":
                preds.append(self.attrib())
            elif c == ":" and self.peek(2) != "::":
                preds.append(self.pseudo_class(tag, allow_negation))
            else:
                break
        if self.i == start:
            return None
        return tag, "".join(f"[{p}]" for p in preds)

    def attrib(self):
        self.i += 1
        self.skip_ws()
        name = self.ident()
        if not re.fullmatch(r"[A-Za-z_][\w\-.]*", name):
            self.error("unsupported attribute name")
        a = "@" + name
        self.skip_ws()
        if self.peek() == "]":
            self.i += 1
            return a
        op = None
        for cand in ("~=", "|=", "^=", "$=", "*=", "!=", "="):
            if self.s.startswith(cand, self.i):
                op = cand
                break
        if op is None:
            self.error("expected attribute operator")
        self.i += len(op)
        self.skip_ws()
        if self.peek() in ("'", '"'):
            val = self.string()
        elif not self.eof() and _IDENT.match(self.s, self.i):
            val = self.ident()
        else:
            self.error("expected attribute value")
        self.skip_ws()
        if self.peek() != "]":
            self.error("expected ']'")
        self.i += 1
        v = _literal(val)
        if op == "=":
            return f"{a} = {v}"
        if op == "!=":
            return f"not({a}) or {a} != {v}"
        if op == "~=":
            if not val or re.search(r"\s", val):
                return "false()"
            return f"{a} and contains(concat(' ', normalize-space({a}), ' '), {_literal(' ' + val + ' ')})"
        if op == "|=":
            return f"{a} = {v} or starts-with({a}, {_literal(val + '-')})"
        if not val:
            return "false()"
        if op == "^=":
            return f"starts-with({a}, {v})"
        if op == "$=":
            return f"substring({a}, string-length({a}) - {len(val) - 1}) = {v}"
        return f"contains({a}, {v})"

    def args(self):
        if self.peek() != "(":
            self.error("expected '('")
        depth = 0
        j = self.i
        while j < len(self.s):
            if self.s[j] == "(":
                depth += 1
            elif self.s[j] == ")":
                depth -= 1
                if depth == 0:
                    arg = self.s[self.i + 1:j]
                    self.i = j + 1
                    return arg
            j += 1
        self.error("unterminated '('")

    def pseudo_class(self, tag, allow_negation):
        self.i += 1
        name = self.ident().lower()
        prec = "count(preceding-sibling::*)"
        foll = "count(following-sibling::*)"
        typed = tag != "*"
        tprec = f"count(preceding-sibling::{tag})"
        tfoll = f"count(following-sibling::{tag})"
        simple = {
            "first-child": f"{prec} = 0",
            "last-child": f"{foll} = 0",
            "only-child": f"{prec} = 0 and {foll} = 0",
            "empty": "not(*) and not(string-length())",
            "root": "not(parent::*)",
        }
        if name in simple:
            return simple[name]
        if name in ("first-of-type", "last-of-type", "only-of-type"):
            if not typed:
                self.error(f":{name} requires an element name")
            return {"first-of-type": f"{tprec} = 0",
                    "last-of-type": f"{tfoll} = 0",
                    "only-of-type": f"{tprec} = 0 and {tfoll} = 0"}[name]
        if name in ("nth-child", "nth-last-child", "nth-of-type", "nth-last-of-type"):
            arg = self.args()
            a, b = self._nth(arg)
            if name.endswith("of-type") and not typed:
                self.error(f":{name} requires an element name")
            counter = {"nth-child": prec, "nth-last-child": foll,
                       "nth-of-type": tprec, "nth-last-of-type": tfoll}[name]
            pos = f"({counter} + 1)"
            if a == 0:
                return f"{pos} = {b}"
            return f"({pos} - {b}) mod {a} = 0 and ({pos} - {b}) div {a} >= 0"
        if name == "not":
            if not allow_negation:
                self.error("nested :not() is not supported")
            arg = self.args()
            sub = _Parser(arg.strip())
            step = sub.compound(allow_negation=False)
            if step is None or not sub.eof():
                self.error("invalid argument to :not()")
            parts = []
            if step[0] != "*":
                parts.append(f"self::{step[0]}")
            parts.extend(f"({p})" for p in _split_preds(step[1]))
            return "not(" + (" and ".join(parts) or "true()") + ")"
        self.error(f"unsupported pseudo-class :{name}")

    def _nth(self, arg):
        m = _NTH.match(arg)
        if not m:
            self.error("invalid nth expression")
        odd, even, a, sign, b, only = m.groups()
        if odd:
            return 2, 1
        if even:
            return 2, 0
        if only is not None:
            return 0, int(only)
        a = {"": 1, "+": 1, "-": -1}.get(a, None) if a in ("", "+", "-") else int(a)
        b = int(b) if b else 0
        if sign == "-":
            b = -b
        return a, b


def _split_preds(preds):
    out, depth, buf = [], 0, []
    quote = None
    for ch in preds:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "'\"":
            quote = ch
            buf.append(ch)
        elif ch == "[":
            if depth:
                buf.append(ch)
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth:
                buf.append(ch)
            else:
                out.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    return out


def translate(selector):
    """Translate a CSS selector group.

    Returns ``(xpath, text_mode)`` where ``text_mode`` is None, ``"direct"`` or
    ``"descendant"``. Raises CSSError on invalid selectors or mixed text modes.
    """
    if not selector.strip():
        raise CSSError("empty selector")
    parts = _Parser(selector).parse_group()
    modes = {m for _, m in parts}
    if len(modes) > 1:
        raise CSSError("cannot mix different ::text modes (or text and element selectors) in one query")
    xpath = " | ".join(x for x, _ in parts)
    return xpath, modes.pop()
