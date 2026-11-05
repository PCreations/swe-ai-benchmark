"""Language-neutral node-type selectors (``kind: "selector"``).

Each generic selector name maps, per language, to a set of tree-sitter node
types and/or a predicate over nodes.  ``find_selector_matches`` walks a parsed
tree and yields every node (nested ones included) matching the selector.
"""
from __future__ import annotations

from typing import Callable, Dict, Iterator, List, Optional, Set, Tuple

from tree_sitter import Node

Predicate = Callable[[Node], bool]

SELECTOR_NAMES = (
    "program", "module", "namespace", "import", "export", "declaration", "definition",
    "variable_declaration", "constant_declaration", "type_declaration",
    "function_declaration", "method_declaration", "class_declaration",
    "interface_declaration", "struct_declaration", "enum_declaration", "field_declaration",
    "type", "generic_type", "parameter", "argument", "block", "statement",
    "return_statement", "throw_statement", "break_statement", "continue_statement",
    "if_statement", "else_clause", "switch_statement", "case_clause", "for_statement",
    "while_statement", "do_while_statement", "try_statement", "catch_clause",
    "finally_clause", "expression", "assignment_expression", "call_expression",
    "member_expression", "subscript_expression", "binary_expression", "unary_expression",
    "conditional_expression", "literal", "string_literal", "numeric_literal",
    "boolean_literal", "null_literal", "array_literal", "object_literal", "annotation",
    "decorator", "attribute", "access_modifier", "operator", "identifier", "comment",
)


def _text(node: Node) -> str:
    return node.text.decode("utf-8", "replace") if node.text is not None else ""


def _has_child_type(node: Node, types: Set[str]) -> bool:
    return any(c.type in types for c in node.children)


def _parent_type(node: Node) -> Optional[str]:
    p = node.parent
    return p.type if p is not None else None


def _named_child_of(parent_types: Set[str]) -> Predicate:
    def pred(node: Node) -> bool:
        return (node.is_named and node.type != "comment"
                and _parent_type(node) in parent_types)
    return pred


# --------------------------------------------------------------------------
# Python
# --------------------------------------------------------------------------

_PY_LITERAL_STR = {"string", "concatenated_string"}
_PY_LITERAL_NUM = {"integer", "float"}
_PY_LITERAL_BOOL = {"true", "false"}
_PY_LITERAL_NULL = {"none"}
_PY_LITERAL_ARR = {"list", "tuple", "set"}
_PY_LITERAL_OBJ = {"dictionary"}
_PY_LITERALS = (_PY_LITERAL_STR | _PY_LITERAL_NUM | _PY_LITERAL_BOOL | _PY_LITERAL_NULL
                | _PY_LITERAL_ARR | _PY_LITERAL_OBJ)


def _py_is_method(node: Node) -> bool:
    if node.type != "function_definition":
        return False
    p = node.parent
    if p is not None and p.type == "decorated_definition":
        p = p.parent
    return p is not None and p.type == "block" and _parent_type(p) == "class_definition"


def _py_is_assignment_stmt(node: Node) -> bool:
    return node.type == "assignment" and _parent_type(node) == "expression_statement"


def _py_is_constant(node: Node) -> bool:
    if not _py_is_assignment_stmt(node):
        return False
    left = node.child_by_field_name("left")
    if left is None or left.type != "identifier":
        return False
    name = _text(left)
    return name.isupper() or (name.upper() == name and any(ch.isalpha() for ch in name))


def _py_is_type_alias(node: Node) -> bool:
    if node.type == "type_alias_statement":
        return True
    if not _py_is_assignment_stmt(node):
        return False
    t = node.child_by_field_name("type")
    return t is not None and _text(t) == "TypeAlias"


def _py_is_field(node: Node) -> bool:
    # Assignments directly in a class body.
    if not _py_is_assignment_stmt(node):
        return False
    stmt = node.parent
    blk = stmt.parent if stmt is not None else None
    return blk is not None and blk.type == "block" and _parent_type(blk) == "class_definition"


_PY_STATEMENTS = {
    "expression_statement", "return_statement", "raise_statement", "break_statement",
    "continue_statement", "pass_statement", "if_statement", "for_statement",
    "while_statement", "try_statement", "with_statement", "match_statement",
    "import_statement", "import_from_statement", "future_import_statement",
    "global_statement", "nonlocal_statement", "assert_statement", "delete_statement",
    "exec_statement", "print_statement", "function_definition", "class_definition",
    "decorated_definition", "type_alias_statement",
}
_PY_EXPRESSIONS = {
    "call", "attribute", "subscript", "binary_operator", "boolean_operator",
    "comparison_operator", "unary_operator", "not_operator", "conditional_expression",
    "lambda", "await", "named_expression", "parenthesized_expression", "identifier",
    "list_comprehension", "dictionary_comprehension", "set_comprehension",
    "generator_expression", "assignment", "augmented_assignment",
} | _PY_LITERALS
_PY_OPERATOR_TOKENS = {
    "+", "-", "*", "/", "//", "%", "**", "@", "<<", ">>", "&", "|", "^", "~",
    "<", ">", "<=", ">=", "==", "!=", "<>", "=", "+=", "-=", "*=", "/=", "//=", "%=",
    "**=", "@=", "<<=", ">>=", "&=", "|=", "^=", ":=", "and", "or", "not", "in", "is",
}

PYTHON: Dict[str, Tuple[Set[str], Optional[Predicate]]] = {
    "program": ({"module"}, None),
    "module": ({"module"}, None),
    "namespace": (set(), None),
    "import": ({"import_statement", "import_from_statement", "future_import_statement"}, None),
    "export": (set(), None),
    "declaration": ({"function_definition", "class_definition", "type_alias_statement"},
                    _py_is_assignment_stmt),
    "definition": ({"function_definition", "class_definition"}, None),
    "variable_declaration": (set(), _py_is_assignment_stmt),
    "constant_declaration": (set(), _py_is_constant),
    "type_declaration": ({"type_alias_statement"}, _py_is_type_alias),
    "function_declaration": ({"function_definition"}, None),
    "method_declaration": (set(), _py_is_method),
    "class_declaration": ({"class_definition"}, None),
    "interface_declaration": (set(), None),
    "struct_declaration": (set(), None),
    "enum_declaration": (set(), None),
    "field_declaration": (set(), _py_is_field),
    "type": ({"type"}, None),
    "generic_type": ({"generic_type"}, None),
    "parameter": (set(), _named_child_of({"parameters", "lambda_parameters"})),
    "argument": (set(), _named_child_of({"argument_list"})),
    "block": ({"block"}, None),
    "statement": (_PY_STATEMENTS, None),
    "return_statement": ({"return_statement"}, None),
    "throw_statement": ({"raise_statement"}, None),
    "break_statement": ({"break_statement"}, None),
    "continue_statement": ({"continue_statement"}, None),
    "if_statement": ({"if_statement"}, None),
    "else_clause": ({"else_clause", "elif_clause"}, None),
    "switch_statement": ({"match_statement"}, None),
    "case_clause": ({"case_clause"}, None),
    "for_statement": ({"for_statement"}, None),
    "while_statement": ({"while_statement"}, None),
    "do_while_statement": (set(), None),
    "try_statement": ({"try_statement"}, None),
    "catch_clause": ({"except_clause", "except_group_clause"}, None),
    "finally_clause": ({"finally_clause"}, None),
    "expression": (_PY_EXPRESSIONS, None),
    "assignment_expression": ({"assignment", "augmented_assignment", "named_expression"}, None),
    "call_expression": ({"call"}, None),
    "member_expression": ({"attribute"}, None),
    "subscript_expression": ({"subscript"}, None),
    "binary_expression": ({"binary_operator", "boolean_operator", "comparison_operator"}, None),
    "unary_expression": ({"unary_operator", "not_operator"}, None),
    "conditional_expression": ({"conditional_expression"}, None),
    "literal": (_PY_LITERALS, None),
    "string_literal": (_PY_LITERAL_STR, None),
    "numeric_literal": (_PY_LITERAL_NUM, None),
    "boolean_literal": (_PY_LITERAL_BOOL, None),
    "null_literal": (_PY_LITERAL_NULL, None),
    "array_literal": (_PY_LITERAL_ARR, None),
    "object_literal": (_PY_LITERAL_OBJ, None),
    "annotation": ({"type"}, None),
    "decorator": ({"decorator"}, None),
    "attribute": (set(), None),
    "access_modifier": (set(), None),
    "operator": (set(), lambda n: not n.is_named and n.type in _PY_OPERATOR_TOKENS),
    "identifier": ({"identifier"}, None),
    "comment": ({"comment"}, None),
}

# --------------------------------------------------------------------------
# JavaScript
# --------------------------------------------------------------------------

_JS_LITERAL_STR = {"string", "template_string"}
_JS_LITERAL_NUM = {"number"}
_JS_LITERAL_BOOL = {"true", "false"}
_JS_LITERAL_NULL = {"null", "undefined"}
_JS_LITERAL_ARR = {"array"}
_JS_LITERAL_OBJ = {"object"}
_JS_LITERALS = (_JS_LITERAL_STR | _JS_LITERAL_NUM | _JS_LITERAL_BOOL | _JS_LITERAL_NULL
                | _JS_LITERAL_ARR | _JS_LITERAL_OBJ | {"regex"})
_JS_FUNCS = {"function_declaration", "generator_function_declaration"}
_JS_STATEMENTS = {
    "expression_statement", "return_statement", "throw_statement", "break_statement",
    "continue_statement", "if_statement", "switch_statement", "for_statement",
    "for_in_statement", "while_statement", "do_statement", "try_statement",
    "statement_block", "empty_statement", "labeled_statement", "debugger_statement",
    "with_statement", "import_statement", "export_statement", "lexical_declaration",
    "variable_declaration", "function_declaration", "generator_function_declaration",
    "class_declaration",
}
_JS_EXPRESSIONS = {
    "assignment_expression", "augmented_assignment_expression", "call_expression",
    "new_expression", "member_expression", "subscript_expression", "binary_expression",
    "unary_expression", "update_expression", "ternary_expression", "await_expression",
    "yield_expression", "arrow_function", "function_expression", "function", "class",
    "parenthesized_expression", "sequence_expression", "identifier", "this",
} | _JS_LITERALS
_JS_OPERATOR_TOKENS = {
    "+", "-", "*", "/", "%", "**", "<<", ">>", ">>>", "&", "|", "^", "~", "!", "&&",
    "||", "??", "<", ">", "<=", ">=", "==", "!=", "===", "!==", "=", "+=", "-=", "*=",
    "/=", "%=", "**=", "<<=", ">>=", ">>>=", "&=", "|=", "^=", "&&=", "||=", "??=",
    "++", "--", "typeof", "instanceof", "in", "void", "delete",
}


def _js_is_const(node: Node) -> bool:
    return node.type == "lexical_declaration" and _has_child_type(node, {"const"})


JAVASCRIPT: Dict[str, Tuple[Set[str], Optional[Predicate]]] = {
    "program": ({"program"}, None),
    "module": ({"program"}, None),
    "namespace": (set(), None),
    "import": ({"import_statement"}, None),
    "export": ({"export_statement"}, None),
    "declaration": ({"lexical_declaration", "variable_declaration", "class_declaration"}
                    | _JS_FUNCS, None),
    "definition": ({"method_definition", "field_definition", "class_declaration"} | _JS_FUNCS,
                   None),
    "variable_declaration": ({"lexical_declaration", "variable_declaration"}, None),
    "constant_declaration": (set(), _js_is_const),
    "type_declaration": (set(), None),
    "function_declaration": (_JS_FUNCS, None),
    "method_declaration": ({"method_definition"}, None),
    "class_declaration": ({"class_declaration"}, None),
    "interface_declaration": (set(), None),
    "struct_declaration": (set(), None),
    "enum_declaration": (set(), None),
    "field_declaration": ({"field_definition"}, None),
    "type": (set(), None),
    "generic_type": (set(), None),
    "parameter": (set(), _named_child_of({"formal_parameters"})),
    "argument": (set(), _named_child_of({"arguments"})),
    "block": ({"statement_block", "class_body"}, None),
    "statement": (_JS_STATEMENTS, None),
    "return_statement": ({"return_statement"}, None),
    "throw_statement": ({"throw_statement"}, None),
    "break_statement": ({"break_statement"}, None),
    "continue_statement": ({"continue_statement"}, None),
    "if_statement": ({"if_statement"}, None),
    "else_clause": ({"else_clause"}, None),
    "switch_statement": ({"switch_statement"}, None),
    "case_clause": ({"switch_case", "switch_default"}, None),
    "for_statement": ({"for_statement", "for_in_statement"}, None),
    "while_statement": ({"while_statement"}, None),
    "do_while_statement": ({"do_statement"}, None),
    "try_statement": ({"try_statement"}, None),
    "catch_clause": ({"catch_clause"}, None),
    "finally_clause": ({"finally_clause"}, None),
    "expression": (_JS_EXPRESSIONS, None),
    "assignment_expression": ({"assignment_expression", "augmented_assignment_expression"},
                              None),
    "call_expression": ({"call_expression", "new_expression"}, None),
    "member_expression": ({"member_expression"}, None),
    "subscript_expression": ({"subscript_expression"}, None),
    "binary_expression": ({"binary_expression"}, None),
    "unary_expression": ({"unary_expression", "update_expression"}, None),
    "conditional_expression": ({"ternary_expression"}, None),
    "literal": (_JS_LITERALS, None),
    "string_literal": (_JS_LITERAL_STR, None),
    "numeric_literal": (_JS_LITERAL_NUM, None),
    "boolean_literal": (_JS_LITERAL_BOOL, None),
    "null_literal": (_JS_LITERAL_NULL, None),
    "array_literal": (_JS_LITERAL_ARR, None),
    "object_literal": (_JS_LITERAL_OBJ, None),
    "annotation": (set(), None),
    "decorator": ({"decorator"}, None),
    "attribute": (set(), None),
    "access_modifier": (set(), None),
    "operator": (set(), lambda n: not n.is_named and n.type in _JS_OPERATOR_TOKENS),
    "identifier": ({"identifier", "property_identifier", "shorthand_property_identifier",
                    "private_property_identifier"}, None),
    "comment": ({"comment"}, None),
}

# --------------------------------------------------------------------------
# C++
# --------------------------------------------------------------------------

_CPP_LITERAL_STR = {"string_literal", "raw_string_literal", "char_literal",
                    "concatenated_string"}
_CPP_LITERAL_NUM = {"number_literal"}
_CPP_LITERAL_BOOL = {"true", "false"}
_CPP_LITERAL_NULL = {"null", "nullptr"}
_CPP_LITERAL_ARR = {"initializer_list"}
_CPP_LITERALS = (_CPP_LITERAL_STR | _CPP_LITERAL_NUM | _CPP_LITERAL_BOOL | _CPP_LITERAL_NULL)
_CPP_STATEMENTS = {
    "expression_statement", "return_statement", "throw_statement", "break_statement",
    "continue_statement", "if_statement", "switch_statement", "case_statement",
    "for_statement", "for_range_loop", "while_statement", "do_statement", "try_statement",
    "compound_statement", "labeled_statement", "goto_statement", "co_return_statement",
    "co_yield_statement", "declaration",
}
_CPP_EXPRESSIONS = {
    "assignment_expression", "call_expression", "field_expression", "subscript_expression",
    "binary_expression", "unary_expression", "update_expression", "pointer_expression",
    "conditional_expression", "cast_expression", "sizeof_expression", "new_expression",
    "delete_expression", "lambda_expression", "parenthesized_expression",
    "comma_expression", "qualified_identifier", "identifier", "this",
    "compound_literal_expression", "co_await_expression",
} | _CPP_LITERALS
_CPP_OPERATOR_TOKENS = {
    "+", "-", "*", "/", "%", "<<", ">>", "&", "|", "^", "~", "!", "&&", "||", "<", ">",
    "<=", ">=", "==", "!=", "<=>", "=", "+=", "-=", "*=", "/=", "%=", "<<=", ">>=", "&=",
    "|=", "^=", "++", "--", "->", "->*", ".*", "::", "and", "or", "not", "xor", "bitand",
    "bitor", "compl", "and_eq", "or_eq", "xor_eq", "not_eq",
}
_CPP_TYPES = {"primitive_type", "type_identifier", "sized_type_specifier", "template_type",
              "qualified_identifier_type", "type_descriptor", "auto", "placeholder_type_specifier"}


def _cpp_function_declarator(node: Node) -> bool:
    """True for a declaration (prototype) whose declarator is a function declarator."""
    d = node.child_by_field_name("declarator")
    while d is not None and d.type in ("pointer_declarator", "reference_declarator"):
        d = d.child_by_field_name("declarator") or (d.named_children[-1] if d.named_children else None)
    return d is not None and d.type == "function_declarator"


def _cpp_in_class(node: Node) -> bool:
    p = node.parent
    if p is not None and p.type == "template_declaration":
        p = p.parent
    return p is not None and p.type == "field_declaration_list"


def _cpp_is_function(node: Node) -> bool:
    if node.type == "function_definition":
        return True
    if node.type in ("declaration", "field_declaration"):
        return _cpp_function_declarator(node)
    return False


def _cpp_is_method(node: Node) -> bool:
    if node.type == "function_definition":
        if _cpp_in_class(node):
            return True
        d = node.child_by_field_name("declarator")
        if d is not None and d.type == "function_declarator":
            name = d.child_by_field_name("declarator")
            return name is not None and name.type == "qualified_identifier"
        return False
    if node.type == "field_declaration":
        return _cpp_function_declarator(node)
    return False


def _cpp_is_variable(node: Node) -> bool:
    return node.type == "declaration" and not _cpp_function_declarator(node)


def _cpp_is_constant(node: Node) -> bool:
    if not _cpp_is_variable(node) and node.type != "field_declaration":
        return False
    if node.type == "field_declaration" and _cpp_function_declarator(node):
        return False
    for c in node.children:
        if c.type == "type_qualifier" and _text(c) in ("const", "constexpr", "consteval",
                                                        "constinit"):
            return True
    return False


def _cpp_is_field(node: Node) -> bool:
    return node.type == "field_declaration" and not _cpp_function_declarator(node)


CPP: Dict[str, Tuple[Set[str], Optional[Predicate]]] = {
    "program": ({"translation_unit"}, None),
    "module": ({"translation_unit"}, None),
    "namespace": ({"namespace_definition"}, None),
    "import": ({"preproc_include", "using_declaration"}, None),
    "export": (set(), None),
    "declaration": ({"declaration", "field_declaration", "type_definition",
                     "alias_declaration", "template_declaration"}, None),
    "definition": ({"function_definition", "namespace_definition"},
                   lambda n: n.type in ("class_specifier", "struct_specifier",
                                        "enum_specifier", "union_specifier")
                   and n.child_by_field_name("body") is not None),
    "variable_declaration": (set(), _cpp_is_variable),
    "constant_declaration": (set(), _cpp_is_constant),
    "type_declaration": ({"type_definition", "alias_declaration"}, None),
    "function_declaration": (set(), _cpp_is_function),
    "method_declaration": (set(), _cpp_is_method),
    "class_declaration": ({"class_specifier"}, None),
    "interface_declaration": (set(), None),
    "struct_declaration": ({"struct_specifier"}, None),
    "enum_declaration": ({"enum_specifier"}, None),
    "field_declaration": (set(), _cpp_is_field),
    "type": (_CPP_TYPES, None),
    "generic_type": ({"template_type"}, None),
    "parameter": ({"parameter_declaration", "optional_parameter_declaration",
                   "variadic_parameter_declaration"}, None),
    "argument": (set(), _named_child_of({"argument_list"})),
    "block": ({"compound_statement", "field_declaration_list"}, None),
    "statement": (_CPP_STATEMENTS, None),
    "return_statement": ({"return_statement", "co_return_statement"}, None),
    "throw_statement": ({"throw_statement"}, None),
    "break_statement": ({"break_statement"}, None),
    "continue_statement": ({"continue_statement"}, None),
    "if_statement": ({"if_statement"}, None),
    "else_clause": ({"else_clause"}, None),
    "switch_statement": ({"switch_statement"}, None),
    "case_clause": ({"case_statement"}, None),
    "for_statement": ({"for_statement", "for_range_loop"}, None),
    "while_statement": ({"while_statement"}, None),
    "do_while_statement": ({"do_statement"}, None),
    "try_statement": ({"try_statement"}, None),
    "catch_clause": ({"catch_clause"}, None),
    "finally_clause": (set(), None),
    "expression": (_CPP_EXPRESSIONS, None),
    "assignment_expression": ({"assignment_expression"}, None),
    "call_expression": ({"call_expression"}, None),
    "member_expression": ({"field_expression"}, None),
    "subscript_expression": ({"subscript_expression"}, None),
    "binary_expression": ({"binary_expression"}, None),
    "unary_expression": ({"unary_expression", "update_expression", "pointer_expression"},
                         None),
    "conditional_expression": ({"conditional_expression"}, None),
    "literal": (_CPP_LITERALS, None),
    "string_literal": (_CPP_LITERAL_STR, None),
    "numeric_literal": (_CPP_LITERAL_NUM, None),
    "boolean_literal": (_CPP_LITERAL_BOOL, None),
    "null_literal": (_CPP_LITERAL_NULL, None),
    "array_literal": (_CPP_LITERAL_ARR, None),
    "object_literal": (set(), None),
    "annotation": ({"attribute_declaration"}, None),
    "decorator": (set(), None),
    "attribute": ({"attribute_declaration"}, None),
    "access_modifier": ({"access_specifier"}, None),
    "operator": (set(), lambda n: not n.is_named and n.type in _CPP_OPERATOR_TOKENS
                 and _parent_type(n) not in ("template_argument_list",
                                             "template_parameter_list")),
    "identifier": ({"identifier", "field_identifier", "type_identifier",
                    "namespace_identifier"}, None),
    "comment": ({"comment"}, None),
}

TABLES = {"python": PYTHON, "javascript": JAVASCRIPT, "cpp": CPP}

for _table in TABLES.values():
    assert set(_table) == set(SELECTOR_NAMES)


def _walk(root: Node) -> Iterator[Node]:
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


def find_selector_matches(selector: str, language: str, root: Node) -> List[Tuple[int, int]]:
    """Return sorted, de-duplicated (start_byte, end_byte) spans of matching nodes."""
    types, pred = TABLES[language][selector]
    if not types and pred is None:
        return []
    spans = set()
    for node in _walk(root):
        if node.type in types or (pred is not None and pred(node)):
            if node.end_byte > node.start_byte:
                spans.add((node.start_byte, node.end_byte))
    return sorted(spans)
