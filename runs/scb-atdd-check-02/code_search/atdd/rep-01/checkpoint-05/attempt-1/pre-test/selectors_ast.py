"""AST node selection for `kind: "selector"` rules.

Sources are parsed with tree-sitter; each generic selector name maps to a
predicate over the language-specific tree-sitter nodes.
"""

import tree_sitter_cpp
import tree_sitter_javascript
import tree_sitter_python
from tree_sitter import Language, Parser

SELECTORS = (
    "program", "module", "namespace", "import", "export", "declaration",
    "definition", "variable_declaration", "constant_declaration",
    "type_declaration", "function_declaration", "method_declaration",
    "class_declaration", "interface_declaration", "struct_declaration",
    "enum_declaration", "field_declaration", "type", "generic_type",
    "parameter", "argument", "block", "statement", "return_statement",
    "throw_statement", "break_statement", "continue_statement",
    "if_statement", "else_clause", "switch_statement", "case_clause",
    "for_statement", "while_statement", "do_while_statement", "try_statement",
    "catch_clause", "finally_clause", "expression", "assignment_expression",
    "call_expression", "member_expression", "subscript_expression",
    "binary_expression", "unary_expression", "conditional_expression",
    "literal", "string_literal", "numeric_literal", "boolean_literal",
    "null_literal", "array_literal", "object_literal", "annotation",
    "decorator", "attribute", "access_modifier", "operator", "identifier",
    "comment",
)

_LANG_MODULES = {
    "python": tree_sitter_python,
    "javascript": tree_sitter_javascript,
    "cpp": tree_sitter_cpp,
}
_PARSERS = {}


def _parser(lang):
    p = _PARSERS.get(lang)
    if p is None:
        p = Parser(Language(_LANG_MODULES[lang].language()))
        _PARSERS[lang] = p
    return p


# --------------------------------------------------------------------------
# Simple type-name tables: selector -> language -> set of node types
# --------------------------------------------------------------------------

_T = {
    "program": {"python": {"module"}, "javascript": {"program"},
                "cpp": {"translation_unit"}},
    "namespace": {"cpp": {"namespace_definition"}},
    "import": {"python": {"import_statement", "import_from_statement",
                          "future_import_statement"},
               "javascript": {"import_statement"},
               "cpp": {"preproc_include"}},
    "export": {"javascript": {"export_statement"}},
    "type": {"python": {"type"},
             "cpp": {"primitive_type", "type_identifier",
                     "sized_type_specifier", "template_type",
                     "placeholder_type_specifier", "type_descriptor"}},
    "generic_type": {"python": {"generic_type"}, "cpp": {"template_type"}},
    "block": {"python": {"block"}, "javascript": {"statement_block"},
              "cpp": {"compound_statement"}},
    "return_statement": {"python": {"return_statement"},
                         "javascript": {"return_statement"},
                         "cpp": {"return_statement", "co_return_statement"}},
    "throw_statement": {"python": {"raise_statement"},
                        "javascript": {"throw_statement"},
                        "cpp": {"throw_statement"}},
    "break_statement": {l: {"break_statement"} for l in _LANG_MODULES},
    "continue_statement": {l: {"continue_statement"} for l in _LANG_MODULES},
    "if_statement": {l: {"if_statement"} for l in _LANG_MODULES},
    "else_clause": {l: {"else_clause"} for l in _LANG_MODULES},
    "switch_statement": {"python": {"match_statement"},
                         "javascript": {"switch_statement"},
                         "cpp": {"switch_statement"}},
    "case_clause": {"python": {"case_clause"},
                    "javascript": {"switch_case", "switch_default"},
                    "cpp": {"case_statement"}},
    "for_statement": {"python": {"for_statement"},
                      "javascript": {"for_statement", "for_in_statement"},
                      "cpp": {"for_statement", "for_range_loop"}},
    "while_statement": {l: {"while_statement"} for l in _LANG_MODULES},
    "do_while_statement": {"javascript": {"do_statement"},
                           "cpp": {"do_statement"}},
    "try_statement": {"python": {"try_statement"},
                      "javascript": {"try_statement"},
                      "cpp": {"try_statement", "seh_try_statement"}},
    "catch_clause": {"python": {"except_clause", "except_group_clause"},
                     "javascript": {"catch_clause"},
                     "cpp": {"catch_clause", "seh_except_clause"}},
    "finally_clause": {"python": {"finally_clause"},
                       "javascript": {"finally_clause"},
                       "cpp": {"seh_finally_clause"}},
    "assignment_expression": {
        "python": {"assignment", "augmented_assignment", "named_expression"},
        "javascript": {"assignment_expression",
                       "augmented_assignment_expression"},
        "cpp": {"assignment_expression"}},
    "call_expression": {"python": {"call"}, "javascript": {"call_expression"},
                        "cpp": {"call_expression"}},
    "member_expression": {"python": {"attribute"},
                          "javascript": {"member_expression"},
                          "cpp": {"field_expression"}},
    "subscript_expression": {"python": {"subscript"},
                             "javascript": {"subscript_expression"},
                             "cpp": {"subscript_expression"}},
    "binary_expression": {
        "python": {"binary_operator", "boolean_operator",
                   "comparison_operator"},
        "javascript": {"binary_expression"},
        "cpp": {"binary_expression"}},
    "unary_expression": {
        "python": {"unary_operator", "not_operator"},
        "javascript": {"unary_expression", "update_expression"},
        "cpp": {"unary_expression", "update_expression",
                "pointer_expression"}},
    "conditional_expression": {"python": {"conditional_expression"},
                               "javascript": {"ternary_expression"},
                               "cpp": {"conditional_expression"}},
    "string_literal": {"python": {"string", "concatenated_string"},
                       "javascript": {"string", "template_string"},
                       "cpp": {"string_literal", "raw_string_literal",
                               "concatenated_string"}},
    "numeric_literal": {"python": {"integer", "float"},
                        "javascript": {"number"},
                        "cpp": {"number_literal"}},
    "boolean_literal": {l: {"true", "false"} for l in _LANG_MODULES},
    "null_literal": {"python": {"none"}, "javascript": {"null"},
                     "cpp": {"null"}},
    "array_literal": {"python": {"list", "tuple"}, "javascript": {"array"},
                      "cpp": {"initializer_list"}},
    "object_literal": {"python": {"dictionary"}, "javascript": {"object"}},
    "annotation": {"python": {"type"}},
    "decorator": {"python": {"decorator"}, "javascript": {"decorator"}},
    "attribute": {"cpp": {"attribute_declaration"}},
    "access_modifier": {"cpp": {"access_specifier"}},
    "identifier": {
        "python": {"identifier"},
        "javascript": {"identifier", "property_identifier",
                       "shorthand_property_identifier",
                       "private_property_identifier"},
        "cpp": {"identifier", "field_identifier", "type_identifier",
                "namespace_identifier"}},
    "comment": {"python": {"comment"},
                "javascript": {"comment", "html_comment"},
                "cpp": {"comment"}},
}
_T["module"] = _T["program"]

_EXPRESSIONS = {
    "python": {"call", "attribute", "subscript", "binary_operator",
               "boolean_operator", "comparison_operator", "unary_operator",
               "not_operator", "conditional_expression", "lambda", "await",
               "parenthesized_expression", "named_expression", "list",
               "dictionary", "set", "tuple", "list_comprehension",
               "dictionary_comprehension", "set_comprehension",
               "generator_expression", "string", "concatenated_string",
               "integer", "float", "true", "false", "none", "yield",
               "assignment", "augmented_assignment"},
    "javascript": {"call_expression", "member_expression",
                   "subscript_expression", "binary_expression",
                   "unary_expression", "update_expression",
                   "ternary_expression", "assignment_expression",
                   "augmented_assignment_expression", "arrow_function",
                   "function_expression", "generator_function", "class",
                   "new_expression", "await_expression", "yield_expression",
                   "parenthesized_expression", "sequence_expression",
                   "array", "object", "string", "template_string", "number",
                   "regex", "true", "false", "null", "this", "super"},
    "cpp": {"call_expression", "field_expression", "subscript_expression",
            "binary_expression", "unary_expression", "update_expression",
            "pointer_expression", "conditional_expression",
            "assignment_expression", "cast_expression", "sizeof_expression",
            "alignof_expression", "new_expression", "delete_expression",
            "lambda_expression", "parenthesized_expression",
            "comma_expression", "compound_literal_expression",
            "co_await_expression", "fold_expression", "string_literal",
            "raw_string_literal", "concatenated_string", "char_literal",
            "number_literal", "true", "false", "null", "this",
            "user_defined_literal"},
}

_LITERAL_KEYS = ("string_literal", "numeric_literal", "boolean_literal",
                 "null_literal", "array_literal", "object_literal")

_OP_CHARS = set("+-*/%=<>!&|^~?@:")
_PY_WORD_OPS = {"and", "or", "not", "in", "is"}
_PY_WORD_OP_PARENTS = {"boolean_operator", "not_operator",
                       "comparison_operator"}

_STATEMENT_EXTRA = {
    "python": {"function_definition", "class_definition",
               "decorated_definition"},
    "javascript": {"variable_declaration", "lexical_declaration",
                   "function_declaration", "generator_function_declaration",
                   "class_declaration"},
    "cpp": {"declaration"},
}


def _in(types, node, lang):
    return node.type in types.get(lang, ())


# --------------------------------------------------------------------------
# Predicates needing context
# --------------------------------------------------------------------------

def _py_in_class_body(node):
    parent = node.parent
    if parent is not None and parent.type == "decorated_definition":
        parent = parent.parent
    return (parent is not None and parent.type == "block"
            and parent.parent is not None
            and parent.parent.type == "class_definition")


def _cpp_in_class_body(node):
    parent = node.parent
    if parent is not None and parent.type == "template_declaration":
        parent = parent.parent
    return parent is not None and parent.type == "field_declaration_list"


def _cpp_has_function_declarator(node):
    decl = node.child_by_field_name("declarator")
    while decl is not None:
        if decl.type == "function_declarator":
            return True
        if decl.type in ("pointer_declarator", "reference_declarator",
                         "attributed_declarator", "parenthesized_declarator"):
            nxt = decl.child_by_field_name("declarator")
            if nxt is None:
                nxt = next((c for c in decl.named_children
                            if c.type.endswith("declarator")), None)
            decl = nxt
            continue
        return False
    return False


def _has_body(node):
    return node.child_by_field_name("body") is not None


def _py_assign_stmt(node):
    """Python assignment that is a statement (`x = 1`)."""
    return (node.type == "assignment" and node.parent is not None
            and node.parent.type == "expression_statement")


def _is_variable_declaration(node, lang):
    if lang == "python":
        return _py_assign_stmt(node) and not _py_in_class_body(node.parent)
    if lang == "javascript":
        return node.type in ("variable_declaration", "lexical_declaration")
    return (node.type == "declaration"
            and not _cpp_has_function_declarator(node))


def _is_constant_declaration(node, lang):
    if not _is_variable_declaration(node, lang):
        return False
    if lang == "python":
        left = node.child_by_field_name("left")
        return (left is not None and left.type == "identifier"
                and left.text.decode("utf-8", "replace").isupper())
    if lang == "javascript":
        return (node.type == "lexical_declaration" and node.child_count
                and node.children[0].type == "const")
    return any(c.type == "type_qualifier"
               and c.text in (b"const", b"constexpr", b"constinit")
               for c in node.children)


def _is_function_declaration(node, lang):
    if lang == "python":
        return node.type == "function_definition" and not _py_in_class_body(node)
    if lang == "javascript":
        return node.type in ("function_declaration",
                             "generator_function_declaration")
    if node.type == "function_definition":
        return not _cpp_in_class_body(node)
    if node.type == "declaration":
        return _cpp_has_function_declarator(node)
    return False


def _is_method_declaration(node, lang):
    if lang == "python":
        return node.type == "function_definition" and _py_in_class_body(node)
    if lang == "javascript":
        return node.type == "method_definition"
    if node.type == "function_definition":
        return _cpp_in_class_body(node)
    if node.type == "field_declaration":
        return _cpp_has_function_declarator(node)
    return False


def _is_class_declaration(node, lang):
    if lang == "python":
        return node.type == "class_definition"
    if lang == "javascript":
        return node.type in ("class_declaration", "class")
    return node.type == "class_specifier" and _has_body(node)


def _is_struct_declaration(node, lang):
    return (lang == "cpp" and node.type in ("struct_specifier",
                                            "union_specifier")
            and _has_body(node))


def _is_enum_declaration(node, lang):
    return lang == "cpp" and node.type == "enum_specifier" and _has_body(node)


def _is_field_declaration(node, lang):
    if lang == "python":
        return _py_assign_stmt(node) and _py_in_class_body(node.parent)
    if lang == "javascript":
        return node.type == "field_definition"
    return (node.type == "field_declaration"
            and not _cpp_has_function_declarator(node))


def _is_type_declaration(node, lang):
    if lang == "python":
        return node.type == "type_alias_statement"
    if lang == "cpp":
        return node.type in ("type_definition", "alias_declaration")
    return False


def _is_definition(node, lang):
    return (_is_function_declaration(node, lang) and node.type != "declaration"
            or _is_method_declaration(node, lang)
            and node.type != "field_declaration"
            or _is_class_declaration(node, lang)
            or _is_struct_declaration(node, lang)
            or _is_enum_declaration(node, lang)
            or (lang == "cpp" and node.type in ("namespace_definition",
                                                "concept_definition")))


def _is_declaration(node, lang):
    return (_is_variable_declaration(node, lang)
            or _is_function_declaration(node, lang)
            or _is_method_declaration(node, lang)
            or _is_class_declaration(node, lang)
            or _is_struct_declaration(node, lang)
            or _is_enum_declaration(node, lang)
            or _is_field_declaration(node, lang)
            or _is_type_declaration(node, lang)
            or (lang == "cpp" and node.type in ("namespace_definition",
                                                "using_declaration",
                                                "static_assert_declaration",
                                                "template_declaration")))


def _is_parameter(node, lang):
    parent = node.parent
    if parent is None or not node.is_named or node.type == "comment":
        return False
    if lang == "python":
        return parent.type in ("parameters", "lambda_parameters") \
            and node.type not in ("positional_separator", "keyword_separator")
    if lang == "javascript":
        return parent.type == "formal_parameters"
    return parent.type == "parameter_list"


def _is_argument(node, lang):
    parent = node.parent
    if parent is None or not node.is_named or node.type == "comment":
        return False
    if lang == "python":
        return parent.type == "argument_list"
    if lang == "javascript":
        return parent.type == "arguments"
    return parent.type == "argument_list"


def _is_statement(node, lang):
    t = node.type
    if t.endswith("_statement"):
        return not (lang == "cpp" and t == "case_statement")
    if lang == "cpp" and t in ("for_range_loop", "compound_statement"):
        return True
    return t in _STATEMENT_EXTRA.get(lang, ())


def _is_expression(node, lang):
    return node.type in _EXPRESSIONS[lang]


def _is_literal(node, lang):
    if lang == "cpp" and node.type == "char_literal":
        return True
    return any(_in(_T[k], node, lang) for k in _LITERAL_KEYS)


def _is_operator(node, lang):
    if node.is_named or node.child_count:
        return False
    parent = node.parent
    if parent is None:
        return False
    t = node.type
    if lang == "python" and t in _PY_WORD_OPS:
        return parent.type in _PY_WORD_OP_PARENTS
    if not t or not all(c in _OP_CHARS for c in t):
        return False
    # ':' alone is punctuation (slices, labels, dict pairs ...)
    if t in (":", "::"):
        return False
    return True


_PREDICATES = {
    "variable_declaration": _is_variable_declaration,
    "constant_declaration": _is_constant_declaration,
    "function_declaration": _is_function_declaration,
    "method_declaration": _is_method_declaration,
    "class_declaration": _is_class_declaration,
    "struct_declaration": _is_struct_declaration,
    "enum_declaration": _is_enum_declaration,
    "interface_declaration": lambda node, lang: False,
    "field_declaration": _is_field_declaration,
    "type_declaration": _is_type_declaration,
    "definition": _is_definition,
    "declaration": _is_declaration,
    "parameter": _is_parameter,
    "argument": _is_argument,
    "statement": _is_statement,
    "expression": _is_expression,
    "literal": _is_literal,
    "operator": _is_operator,
}


def _predicate(selector):
    if selector in _PREDICATES:
        return _PREDICATES[selector]
    types = _T[selector]
    return lambda node, lang: node.type in types.get(lang, ())


# --------------------------------------------------------------------------
# Parsing / searching
# --------------------------------------------------------------------------

class SourceTree:
    """Parsed source with byte -> character offset conversion."""

    def __init__(self, text, lang):
        self.lang = lang
        self.text = text
        data = text.encode("utf-8", "surrogatepass")
        self.tree = _parser(lang).parse(data)
        if len(data) == len(text):
            self._b2c = None
        else:
            b2c = [0] * (len(data) + 1)
            b = 0
            for i, ch in enumerate(text):
                n = len(ch.encode("utf-8", "surrogatepass"))
                for k in range(n):
                    b2c[b + k] = i
                b += n
            b2c[b] = len(text)
            self._b2c = b2c

    def char_offset(self, byte_offset):
        return byte_offset if self._b2c is None else self._b2c[byte_offset]

    def iter_nodes(self):
        """All nodes (named and anonymous) in document order."""
        cursor = self.tree.walk()
        while True:
            yield cursor.node
            if cursor.goto_first_child():
                continue
            while not cursor.goto_next_sibling():
                if not cursor.goto_parent():
                    return


def find_selector(source_tree, selector):
    """Yield (start_char, end_char) of nodes matching `selector`."""
    pred = _predicate(selector)
    lang = source_tree.lang
    text = source_tree.text
    want_named = selector != "operator"
    seen = set()
    for node in source_tree.iter_nodes():
        if node.type == "ERROR" or node.is_missing:
            continue
        if want_named and not node.is_named:
            continue
        if pred(node, lang):
            start = source_tree.char_offset(node.start_byte)
            end = source_tree.char_offset(node.end_byte)
            # Some nodes (e.g. preprocessor lines) include the trailing newline.
            while end > start and text[end - 1] in " \t\r\n":
                end -= 1
            span = (start, end)
            if span in seen:
                continue
            seen.add(span)
            yield span
