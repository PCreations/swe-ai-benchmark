"""Expression language: tokenizer, parser (to AST) and evaluator.

AST nodes are tuples:
  ("lit", value) | ("var", name) | ("param", key) | ("unary", op, node)
  | ("bin", op, left, right)

`params.key` yields the value bound to `key` in the current sub-pipeline call;
`params` is reserved and never refers to a row field.
"""
import json
import re

_KNOWN_OPS = {"!", "*", "/", "+", "-", "==", "!=", "<", "<=", ">", ">=", "&&", "||"}
_UNARY_OPS = {"-", "!"}
_OP_CHARS = "!*/+-=<>&|^%~"

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<number>\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)
  | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<paren>[()])
  | (?P<dot>\.)
  | (?P<op>[!*/+\-=<>&|^%~]+)
    """,
    re.VERBOSE,
)

# Word aliases kept for backward compatibility with checkpoint 1.
_WORD_OPS = {"and": "&&", "or": "||", "not": "!"}
_LITERALS = {"true": True, "false": False, "null": None}


PARAMS = "params"


class ExprError(ValueError):
    pass


class EvalError(Exception):
    pass


def _split_ops(run):
    """Split a run of operator characters into known operators. Only unary
    operators may directly follow another operator (e.g. `*-`, `&&!`)."""
    if run in _KNOWN_OPS:
        return [run]
    for size in (2, 1):
        head = run[:size]
        if head in _KNOWN_OPS and len(run) > size:
            rest = run[size:]
            if all(c in "-!" for c in rest):
                return [head] + list(rest)
    raise ExprError(f"unsupported operator '{run}'")


def _decode_string(text):
    if text[0] == "'":
        inner = text[1:-1].replace('\\"', '"').replace('"', '\\"').replace("\\'", "'")
        text = '"' + inner + '"'
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise ExprError(f"invalid string literal {text}")


def tokenize(expr):
    tokens = []
    pos = 0
    while pos < len(expr):
        m = _TOKEN_RE.match(expr, pos)
        if not m:
            raise ExprError(f"unexpected character {expr[pos]!r} at position {pos}")
        pos = m.end()
        kind, text = m.lastgroup, m.group()
        if kind == "ws":
            continue
        if kind == "op":
            tokens.extend(("op", t) for t in _split_ops(text))
        elif kind == "paren":
            tokens.append(("op", text))
        elif kind == "dot":
            tokens.append(("dot", text))
        elif kind == "ident":
            if text in _WORD_OPS:
                tokens.append(("op", _WORD_OPS[text]))
            elif text in _LITERALS:
                tokens.append(("lit", _LITERALS[text]))
            else:
                tokens.append(("ident", text))
        elif kind == "number":
            value = float(text) if any(c in text for c in ".eE") else int(text)
            tokens.append(("lit", value))
        else:
            tokens.append(("lit", _decode_string(text)))
    return tokens


_BINARY_LEVELS = [
    {"||"},
    {"&&"},
    {"==", "!=", "<", "<=", ">", ">="},
    {"+", "-"},
    {"*", "/"},
]


class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else (None, None)

    def parse(self):
        if not self.tokens:
            raise ExprError("empty expression")
        node = self.binary(0)
        if self.i != len(self.tokens):
            raise ExprError(f"unexpected token {self._text(self.peek())!r}")
        return node

    @staticmethod
    def _text(tok):
        k, v = tok
        if k == "lit":
            return json.dumps(v)
        return v

    def binary(self, level):
        if level == len(_BINARY_LEVELS):
            return self.unary()
        ops = _BINARY_LEVELS[level]
        left = self.binary(level + 1)
        comparison = level == 2
        while True:
            k, t = self.peek()
            if k == "op" and t in ops:
                self.i += 1
                right = self.binary(level + 1)
                left = ("bin", t, left, right)
                if comparison:
                    k2, t2 = self.peek()
                    if k2 == "op" and t2 in ops:
                        raise ExprError(f"unexpected token {t2!r}")
                    break
            else:
                return left
        return left

    def unary(self):
        k, t = self.peek()
        if k == "op" and t in _UNARY_OPS:
            self.i += 1
            return ("unary", t, self.unary())
        return self.primary()

    def primary(self):
        k, t = self.peek()
        if k == "lit":
            self.i += 1
            return ("lit", t)
        if k == "ident":
            self.i += 1
            if t == PARAMS:
                if self.peek()[0] != "dot":
                    return ("params",)
                self.i += 1
                k2, t2 = self.peek()
                if k2 != "ident":
                    raise ExprError("expected parameter name after 'params.'")
                self.i += 1
                return ("param", t2)
            return ("var", t)
        if k == "op" and t == "(":
            self.i += 1
            node = self.binary(0)
            if self.peek() != ("op", ")"):
                raise ExprError("missing closing parenthesis")
            self.i += 1
            return node
        if k is None:
            raise ExprError("unexpected end of expression")
        raise ExprError(f"unexpected token {self._text((k, t))!r}")


def parse(expr):
    """Parse an expression string into an AST; raises ExprError."""
    return _Parser(tokenize(expr)).parse()


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def _type_of(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def truthy(v):
    if v is None or v is False:
        return False
    if isinstance(v, bool):
        return True
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, (str, list, dict)):
        return len(v) > 0
    return bool(v)


def _arith(op, a, b):
    if a is None or b is None:
        return None
    ta, tb = _type_of(a), _type_of(b)
    if op == "+" and ta == tb == "string":
        return a + b
    if ta != "number" or tb != "number":
        raise EvalError(f"operator '{op}' not supported for {ta} and {tb}")
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if b == 0:
        return None
    if isinstance(a, int) and isinstance(b, int) and a % b == 0:
        return a // b
    return a / b


def _compare(op, a, b):
    if a is None or b is None:
        return False
    ta, tb = _type_of(a), _type_of(b)
    if ta != tb:
        return False
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if ta not in ("number", "string", "bool"):
        return False
    if op == "<":
        return a < b
    if op == "<=":
        return a <= b
    if op == ">":
        return a > b
    return a >= b


def evaluate(node, row, params=None):
    if params is None:
        params = {}
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "var":
        return row.get(node[1])
    if kind == "param":
        return params.get(node[1])
    if kind == "params":
        return dict(params)
    if kind == "unary":
        val = evaluate(node[2], row, params)
        if node[1] == "!":
            return not truthy(val)
        if val is None:
            return None
        if _type_of(val) != "number":
            raise EvalError(f"operator '-' not supported for {_type_of(val)}")
        return -val
    op = node[1]
    if op == "&&":
        return truthy(evaluate(node[2], row, params)) and truthy(evaluate(node[3], row, params))
    if op == "||":
        return truthy(evaluate(node[2], row, params)) or truthy(evaluate(node[3], row, params))
    a = evaluate(node[2], row, params)
    b = evaluate(node[3], row, params)
    if op in ("+", "-", "*", "/"):
        return _arith(op, a, b)
    return _compare(op, a, b)
