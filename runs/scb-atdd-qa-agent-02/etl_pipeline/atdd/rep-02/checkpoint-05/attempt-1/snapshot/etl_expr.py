"""Expression language for ETL filter/map steps: tokenizer, parser (to AST) and evaluator."""
import json
import math
import re


class ExprError(ValueError):
    """Raised for syntactically invalid expressions."""


class EvalError(Exception):
    """Raised for runtime failures while evaluating an expression."""


_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<num>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<str>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<param>params\s*\.\s*[A-Za-z_][A-Za-z0-9_]*)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<bad>\*\*+|//+|===|!==|<>|=>|=<|<<|>>)
  | (?P<op>&&|\|\||>=|<=|==|!=|>|<|!|\+|-|\*|/|\(|\))
  | (?P<badrun>[\^&|=%~?:\#$@\\`]+)
    """,
    re.VERBOSE,
)

# Keyword aliases kept for backward compatibility with earlier pipelines.
_KEYWORD_OPS = {"and": "&&", "or": "||", "not": "!"}
_LITERALS = {"true": True, "false": False, "null": None}
_CMP = {">", ">=", "<", "<=", "==", "!="}


def _tokenize(text):
    tokens = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise ExprError(f"unexpected character {text[pos]!r} at position {pos}")
        kind = m.lastgroup
        value = m.group()
        pos = m.end()
        if kind == "ws":
            continue
        if kind in ("bad", "badrun"):
            raise ExprError(f"unsupported operator '{value}'")
        if kind == "param":
            tokens.append(("param", value.split(".", 1)[1].strip()))
            continue
        if kind == "ident":
            if value == "params":
                tokens.append(("param", None))
                continue
            if value in _KEYWORD_OPS:
                kind, value = "op", _KEYWORD_OPS[value]
            elif value in _LITERALS:
                tokens.append(("lit", _LITERALS[value]))
                continue
        elif kind == "num":
            num = float(value)
            if re.fullmatch(r"\d+", value):
                num = int(value)
            tokens.append(("lit", num))
            continue
        elif kind == "str":
            tokens.append(("lit", _unquote(value)))
            continue
        tokens.append((kind, value))
    return tokens


def _unquote(raw):
    body = raw[1:-1]
    if raw[0] == "'":
        body = body.replace('\\\'', "'").replace('"', '\\"')
    try:
        return json.loads('"' + body + '"')
    except ValueError:
        raise ExprError(f"invalid string literal {raw}")


class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else (None, None)

    def accept(self, values):
        k, v = self.peek()
        if k == "op" and v in values:
            self.i += 1
            return v
        return None

    def parse(self):
        if not self.tokens:
            raise ExprError("empty expression")
        node = self.or_expr()
        if self.i != len(self.tokens):
            raise ExprError(f"unexpected token {self._show(self.peek())}")
        return node

    @staticmethod
    def _show(tok):
        k, v = tok
        return json.dumps(v) if k == "lit" else repr(v)

    def _binary(self, sub, ops):
        node = sub()
        while True:
            op = self.accept(ops)
            if op is None:
                return node
            node = ("bin", op, node, sub())

    def or_expr(self):
        return self._binary(self.and_expr, {"||"})

    def and_expr(self):
        return self._binary(self.equality, {"&&"})

    def equality(self):
        return self._binary(self.relational, {"==", "!="})

    def relational(self):
        return self._binary(self.additive, {"<", "<=", ">", ">="})

    def additive(self):
        return self._binary(self.term, {"+", "-"})

    def term(self):
        return self._binary(self.unary, {"*", "/"})

    def unary(self):
        op = self.accept({"!", "-", "+"})
        if op is not None:
            return ("un", op, self.unary())
        return self.primary()

    def primary(self):
        k, v = self.peek()
        if k == "lit":
            self.i += 1
            return ("lit", v)
        if k == "ident":
            self.i += 1
            return ("var", v)
        if k == "param":
            self.i += 1
            return ("param", v)
        if self.accept({"("}):
            node = self.or_expr()
            if not self.accept({")"}):
                raise ExprError("missing closing parenthesis")
            return node
        if k is None:
            raise ExprError("unexpected end of expression")
        raise ExprError(f"unexpected token {self._show((k, v))}")


def parse(text):
    """Parse expression text into an AST; raises ExprError on invalid syntax."""
    return _Parser(_tokenize(text)).parse()


# ---------------------------------------------------------------- evaluation

def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def truthy(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if _is_num(v):
        return v != 0
    if isinstance(v, (str, list, dict)):
        return len(v) > 0
    return bool(v)


def _kind(v):
    if isinstance(v, bool):
        return "boolean"
    if _is_num(v):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def _tidy_number(x):
    if isinstance(x, float):
        if not math.isfinite(x):
            return None
        if x.is_integer() and abs(x) < 2 ** 53:
            return int(x)
    return x


def _arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "+" and isinstance(a, str) and isinstance(b, str):
        return a + b
    if not (_is_num(a) and _is_num(b)):
        raise EvalError(f"operator '{op}' not supported for {_kind(a)} and {_kind(b)}")
    if op == "+":
        r = a + b
    elif op == "-":
        r = a - b
    elif op == "*":
        r = a * b
    else:
        if b == 0:
            return None
        r = a / b
    return _tidy_number(r)


def _compare(op, a, b):
    if a is None or b is None:
        return False
    ka, kb = _kind(a), _kind(b)
    if ka != kb:
        return False
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if ka not in ("number", "string"):
        return False
    if op == "<":
        return a < b
    if op == "<=":
        return a <= b
    if op == ">":
        return a > b
    return a >= b


def evaluate(node, row, params=None):
    """Evaluate an AST against a row (dict) and bound sub-pipeline params.

    Raises EvalError on runtime type errors.
    """
    if params is None:
        params = {}
    tag = node[0]
    if tag == "param":
        # `params` is reserved: bare `params` never resolves to a row field.
        return None if node[1] is None else params.get(node[1])
    if tag == "lit":
        return node[1]
    if tag == "var":
        return row.get(node[1])
    if tag == "un":
        op, val = node[1], evaluate(node[2], row, params)
        if op == "!":
            return not truthy(val)
        if val is None:
            return None
        if not _is_num(val):
            raise EvalError(f"unary '{op}' not supported for {_kind(val)}")
        return -val if op == "-" else val
    op, left, right = node[1], node[2], node[3]
    if op == "&&":
        return truthy(evaluate(left, row, params)) and truthy(evaluate(right, row, params))
    if op == "||":
        return truthy(evaluate(left, row, params)) or truthy(evaluate(right, row, params))
    a, b = evaluate(left, row, params), evaluate(right, row, params)
    if op in _CMP:
        return _compare(op, a, b)
    return _arith(op, a, b)
