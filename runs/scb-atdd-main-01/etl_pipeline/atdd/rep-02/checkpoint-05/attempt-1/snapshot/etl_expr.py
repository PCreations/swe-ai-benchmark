"""Expression language: tokenizer, parser (to AST) and evaluator.

Supported: number / string / true / false / null literals, identifiers,
operators ``! * / + - == != < <= > >= && || ( )``. The keywords ``and``,
``or`` and ``not`` are accepted as aliases of ``&&``, ``||`` and ``!``.
"""
import json
import math
import re


class ExprError(ValueError):
    """Raised for syntactically invalid expressions."""


class EvalError(Exception):
    """Raised when an expression cannot be evaluated (e.g. type errors)."""


_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<number>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<badop>\*\*|//|\^+|%+|~+|===|!==|<>|=>|=<|<<|>>|&(?!&)|\|(?!\|)|=(?!=))
  | (?P<op>>=|<=|==|!=|&&|\|\||[-+*/<>()!.])
    """,
    re.VERBOSE,
)

_KEYWORDS = {"and": "&&", "or": "||", "not": "!"}
_LITERALS = {"true": True, "false": False, "null": None}
_COMPARISONS = {">", ">=", "<", "<=", "==", "!="}


def tokenize(expr):
    tokens = []
    pos = 0
    while pos < len(expr):
        m = _TOKEN_RE.match(expr, pos)
        if not m:
            raise ExprError(f"unexpected character {expr[pos]!r} at position {pos}")
        kind = m.lastgroup
        text = m.group()
        pos = m.end()
        if kind == "ws":
            continue
        if kind == "badop":
            raise ExprError(f"unsupported operator '{text}'")
        if kind == "ident":
            if text in _KEYWORDS:
                kind, text = "op", _KEYWORDS[text]
            elif text in _LITERALS:
                tokens.append(("lit", _LITERALS[text]))
                continue
        if kind == "number":
            value = float(text) if any(c in text for c in ".eE") else int(text)
            tokens.append(("lit", value))
            continue
        if kind == "string":
            tokens.append(("lit", _decode_string(text)))
            continue
        tokens.append((kind, text))
    return tokens


def _decode_string(text):
    if text[0] == "'":
        inner = text[1:-1].replace("\\'", "'").replace('"', '\\"')
        text = '"' + inner + '"'
    try:
        return json.loads(text)
    except ValueError:
        raise ExprError(f"invalid string literal {text}")


# AST nodes are tuples:
#   ("lit", value) | ("var", name) | ("un", op, node) | ("bin", op, l, r)

class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else (None, None)

    def accept_op(self, values):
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
        kind, val = tok
        return json.dumps(val) if kind == "lit" else repr(val)

    def _left_assoc(self, sub, ops):
        node = sub()
        while True:
            op = self.accept_op(ops)
            if op is None:
                return node
            node = ("bin", op, node, sub())

    def or_expr(self):
        return self._left_assoc(self.and_expr, {"||"})

    def and_expr(self):
        return self._left_assoc(self.comparison, {"&&"})

    def comparison(self):
        return self._left_assoc(self.additive, _COMPARISONS)

    def additive(self):
        return self._left_assoc(self.term, {"+", "-"})

    def term(self):
        return self._left_assoc(self.unary, {"*", "/"})

    def unary(self):
        op = self.accept_op({"-", "+", "!"})
        if op is not None:
            return ("un", op, self.unary())
        return self.primary()

    def primary(self):
        kind, val = self.peek()
        if kind == "lit":
            self.i += 1
            return ("lit", val)
        if kind == "ident":
            self.i += 1
            if val == "params":
                if not self.accept_op({"."}):
                    raise ExprError("'params' requires member access (params.key)")
                k2, key = self.peek()
                if k2 != "ident":
                    raise ExprError("expected parameter name after 'params.'")
                self.i += 1
                return ("param", key)
            return ("var", val)
        if self.accept_op({"("}):
            node = self.or_expr()
            if not self.accept_op({")"}):
                raise ExprError("unbalanced parentheses")
            return node
        if kind is None:
            raise ExprError("unexpected end of expression")
        raise ExprError(f"unexpected token {self._show((kind, val))}")


def compile_expr(expr):
    """Parse ``expr`` into an AST; raises ExprError on invalid syntax."""
    return _Parser(tokenize(expr)).parse()


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def truthy(v):
    if v is None:
        return False
    return bool(v)


def _norm_num(v):
    if isinstance(v, float) and math.isfinite(v) and v.is_integer():
        return int(v)
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def _type_name(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if _is_num(v):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def _same_kind(a, b):
    return _type_name(a) == _type_name(b)


def _arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "+" and isinstance(a, str) and isinstance(b, str):
        return a + b
    if not (_is_num(a) and _is_num(b)):
        raise EvalError(f"operator '{op}' not supported for "
                        f"{_type_name(a)} and {_type_name(b)}")
    if op == "+":
        return _norm_num(a + b)
    if op == "-":
        return _norm_num(a - b)
    if op == "*":
        return _norm_num(a * b)
    if b == 0:
        return None
    return _norm_num(a / b)


def _compare(op, a, b):
    if a is None or b is None or not _same_kind(a, b):
        return False
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if not (_is_num(a) or isinstance(a, str)):
        return False
    if op == "<":
        return a < b
    if op == "<=":
        return a <= b
    if op == ">":
        return a > b
    return a >= b


def evaluate(node, row, params=None):
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "var":
        return row.get(node[1])
    if kind == "param":
        return (params or {}).get(node[1])
    if kind == "un":
        op, operand = node[1], evaluate(node[2], row, params)
        if op == "!":
            return not truthy(operand)
        if operand is None:
            return None
        if not _is_num(operand):
            raise EvalError(f"unary '{op}' not supported for {_type_name(operand)}")
        return -operand if op == "-" else operand
    op = node[1]
    if op == "&&":
        return (truthy(evaluate(node[2], row, params))
                and truthy(evaluate(node[3], row, params)))
    if op == "||":
        return (truthy(evaluate(node[2], row, params))
                or truthy(evaluate(node[3], row, params)))
    left = evaluate(node[2], row, params)
    right = evaluate(node[3], row, params)
    if op in _COMPARISONS:
        return _compare(op, left, right)
    return _arith(op, left, right)
