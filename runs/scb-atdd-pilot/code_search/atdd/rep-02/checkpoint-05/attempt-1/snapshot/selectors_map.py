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


_COMMENT_TYPES = {"comment", "line_comment", "block_comment"}


def _text(node: Node) -> str:
    return node.text.decode("utf-8", "replace") if node.text is not None else ""


def _has_child_type(node: Node, types: Set[str]) -> bool:
    return any(c.type in types for c in node.children)


def _parent_type(node: Node) -> Optional[str]:
    p = node.parent
    return p.type if p is not None else None


def _named_child_of(parent_types: Set[str]) -> Predicate:
    def pred(node: Node) -> bool:
        return (node.is_named and node.type not in _COMMENT_TYPES and not node.is_extra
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

# --------------------------------------------------------------------------
# Shared helpers for the languages below
# --------------------------------------------------------------------------


def _is_field_of(parent_type: str, field_name: str) -> Predicate:
    """Node that is the ``field_name`` child of a ``parent_type`` node."""
    def pred(node: Node) -> bool:
        p = node.parent
        if p is None or p.type != parent_type:
            return False
        c = p.child_by_field_name(field_name)
        return c is not None and c.id == node.id
    return pred


_C_LIKE_OPERATORS = {
    "+", "-", "*", "/", "%", "<<", ">>", ">>>", "&", "|", "^", "~", "!", "&&", "||", "<",
    ">", "<=", ">=", "==", "!=", "=", "+=", "-=", "*=", "/=", "%=", "<<=", ">>=", ">>>=",
    "&=", "|=", "^=", "&^", "&^=", "++", "--", ":=", "<-", "?", "..", "..=", "instanceof",
}

# --------------------------------------------------------------------------
# Rust
# --------------------------------------------------------------------------

_RS_LITERAL_STR = {"string_literal", "raw_string_literal", "char_literal"}
_RS_LITERAL_NUM = {"integer_literal", "float_literal", "negative_literal"}
_RS_LITERAL_BOOL = {"boolean_literal"}
_RS_LITERAL_ARR = {"array_expression"}
_RS_LITERAL_OBJ = {"struct_expression"}
_RS_LITERALS = (_RS_LITERAL_STR | _RS_LITERAL_NUM | _RS_LITERAL_BOOL)
_RS_FUNCS = {"function_item", "function_signature_item"}
_RS_ITEMS = {
    "function_item", "function_signature_item", "struct_item", "enum_item", "union_item",
    "trait_item", "impl_item", "type_item", "const_item", "static_item", "mod_item",
    "macro_definition", "use_declaration", "extern_crate_declaration", "foreign_mod_item",
    "associated_type",
}
_RS_STATEMENTS = {"expression_statement", "let_declaration", "empty_statement"} | _RS_ITEMS
_RS_EXPRESSIONS = {
    "assignment_expression", "compound_assignment_expr", "call_expression",
    "macro_invocation", "field_expression", "index_expression", "binary_expression",
    "unary_expression", "reference_expression", "type_cast_expression", "try_expression",
    "await_expression", "range_expression", "closure_expression", "if_expression",
    "match_expression", "for_expression", "while_expression", "loop_expression",
    "block", "unsafe_block", "async_block", "return_expression", "break_expression",
    "continue_expression", "parenthesized_expression", "tuple_expression",
    "unit_expression", "identifier", "scoped_identifier", "self",
    "generic_function", "yield_expression",
} | _RS_LITERALS | _RS_LITERAL_ARR | _RS_LITERAL_OBJ
_RS_TYPES = {
    "primitive_type", "type_identifier", "scoped_type_identifier", "generic_type",
    "reference_type", "pointer_type", "tuple_type", "array_type", "function_type",
    "dynamic_type", "abstract_type", "never_type", "unit_type", "bounded_type",
}


def _rs_in_impl_or_trait(node: Node) -> bool:
    p = node.parent
    return (p is not None and p.type == "declaration_list"
            and _parent_type(p) in ("impl_item", "trait_item"))


RUST: Dict[str, Tuple[Set[str], Optional[Predicate]]] = {
    "program": ({"source_file"}, None),
    "module": ({"source_file", "mod_item"}, None),
    "namespace": ({"mod_item"}, None),
    "import": ({"use_declaration", "extern_crate_declaration"}, None),
    "export": (set(), lambda n: n.type in _RS_ITEMS
               and _has_child_type(n, {"visibility_modifier"})),
    "declaration": (_RS_ITEMS | {"let_declaration"}, None),
    "definition": ({"function_item", "struct_item", "enum_item", "union_item", "trait_item",
                    "impl_item", "mod_item", "macro_definition"}, None),
    "variable_declaration": ({"let_declaration", "static_item"}, None),
    "constant_declaration": ({"const_item"}, None),
    "type_declaration": ({"type_item", "associated_type"}, None),
    "function_declaration": (_RS_FUNCS, None),
    "method_declaration": (set(), lambda n: n.type in _RS_FUNCS and _rs_in_impl_or_trait(n)),
    "class_declaration": (set(), None),
    "interface_declaration": ({"trait_item"}, None),
    "struct_declaration": ({"struct_item", "union_item"}, None),
    "enum_declaration": ({"enum_item"}, None),
    "field_declaration": ({"field_declaration"}, None),
    "type": (_RS_TYPES, None),
    "generic_type": ({"generic_type"}, None),
    "parameter": ({"parameter", "self_parameter", "variadic_parameter"},
                  _named_child_of({"closure_parameters"})),
    "argument": (set(), _named_child_of({"arguments"})),
    "block": ({"block", "declaration_list", "field_declaration_list", "match_block",
               "enum_variant_list"}, None),
    "statement": (_RS_STATEMENTS, None),
    "return_statement": ({"return_expression"}, None),
    "throw_statement": (set(), None),
    "break_statement": ({"break_expression"}, None),
    "continue_statement": ({"continue_expression"}, None),
    "if_statement": ({"if_expression"}, None),
    "else_clause": ({"else_clause"}, None),
    "switch_statement": ({"match_expression"}, None),
    "case_clause": ({"match_arm"}, None),
    "for_statement": ({"for_expression"}, None),
    "while_statement": ({"while_expression", "loop_expression"}, None),
    "do_while_statement": (set(), None),
    "try_statement": ({"try_block"}, None),
    "catch_clause": (set(), None),
    "finally_clause": (set(), None),
    "expression": (_RS_EXPRESSIONS, None),
    "assignment_expression": ({"assignment_expression", "compound_assignment_expr"}, None),
    "call_expression": ({"call_expression", "macro_invocation"}, None),
    "member_expression": ({"field_expression"}, None),
    "subscript_expression": ({"index_expression"}, None),
    "binary_expression": ({"binary_expression"}, None),
    "unary_expression": ({"unary_expression", "reference_expression"}, None),
    "conditional_expression": (set(), None),
    "literal": (_RS_LITERALS, None),
    "string_literal": (_RS_LITERAL_STR, None),
    "numeric_literal": (_RS_LITERAL_NUM, None),
    "boolean_literal": (_RS_LITERAL_BOOL, None),
    "null_literal": (set(), None),
    "array_literal": (_RS_LITERAL_ARR, None),
    "object_literal": (_RS_LITERAL_OBJ, None),
    "annotation": ({"attribute_item", "inner_attribute_item"}, None),
    "decorator": (set(), None),
    "attribute": ({"attribute_item", "inner_attribute_item"}, None),
    "access_modifier": ({"visibility_modifier"}, None),
    "operator": (set(), lambda n: not n.is_named and n.type in _C_LIKE_OPERATORS
                 and _parent_type(n) not in ("token_tree", "type_arguments",
                                             "type_parameters")),
    "identifier": ({"identifier", "field_identifier", "type_identifier",
                    "shorthand_field_identifier"}, None),
    "comment": ({"line_comment", "block_comment"}, None),
}

# --------------------------------------------------------------------------
# Java
# --------------------------------------------------------------------------

_JAVA_LITERAL_STR = {"string_literal", "character_literal"}
_JAVA_LITERAL_NUM = {"decimal_integer_literal", "hex_integer_literal", "octal_integer_literal",
                     "binary_integer_literal", "decimal_floating_point_literal",
                     "hex_floating_point_literal"}
_JAVA_LITERAL_BOOL = {"true", "false"}
_JAVA_LITERAL_NULL = {"null_literal"}
_JAVA_LITERAL_ARR = {"array_initializer"}
_JAVA_LITERALS = (_JAVA_LITERAL_STR | _JAVA_LITERAL_NUM | _JAVA_LITERAL_BOOL
                  | _JAVA_LITERAL_NULL | {"class_literal"})
_JAVA_TYPE_DECLS = {"class_declaration", "interface_declaration", "enum_declaration",
                    "record_declaration", "annotation_type_declaration"}
_JAVA_STATEMENTS = {
    "expression_statement", "local_variable_declaration", "return_statement",
    "throw_statement", "break_statement", "continue_statement", "if_statement",
    "switch_expression", "for_statement", "enhanced_for_statement", "while_statement",
    "do_statement", "try_statement", "try_with_resources_statement", "block",
    "labeled_statement", "yield_statement", "synchronized_statement", "assert_statement",
    "explicit_constructor_invocation",
} | _JAVA_TYPE_DECLS
_JAVA_EXPRESSIONS = {
    "assignment_expression", "method_invocation", "object_creation_expression",
    "array_creation_expression", "field_access", "array_access", "binary_expression",
    "unary_expression", "update_expression", "ternary_expression", "lambda_expression",
    "cast_expression", "instanceof_expression", "method_reference",
    "parenthesized_expression", "switch_expression", "identifier", "this", "super",
} | _JAVA_LITERALS | _JAVA_LITERAL_ARR
_JAVA_TYPES = {"type_identifier", "scoped_type_identifier", "generic_type", "array_type",
               "integral_type", "floating_point_type", "boolean_type", "void_type",
               "annotated_type"}


def _java_has_modifier(node: Node, words: Set[str]) -> bool:
    for c in node.children:
        if c.type == "modifiers":
            return any(m.type in words for m in c.children)
    return False


def _java_is_constant(node: Node) -> bool:
    if node.type == "constant_declaration":
        return True
    if node.type == "field_declaration":
        return _java_has_modifier(node, {"final"}) and _java_has_modifier(node, {"static"})
    if node.type == "local_variable_declaration":
        return _java_has_modifier(node, {"final"})
    return False


JAVA: Dict[str, Tuple[Set[str], Optional[Predicate]]] = {
    "program": ({"program"}, None),
    "module": ({"program", "module_declaration"}, None),
    "namespace": ({"package_declaration"}, None),
    "import": ({"import_declaration"}, None),
    "export": (set(), lambda n: n.type in _JAVA_TYPE_DECLS | {"method_declaration",
                                                             "field_declaration"}
               and _java_has_modifier(n, {"public"})),
    "declaration": (_JAVA_TYPE_DECLS | {"method_declaration", "constructor_declaration",
                                        "field_declaration", "local_variable_declaration",
                                        "constant_declaration"}, None),
    "definition": (_JAVA_TYPE_DECLS | {"method_declaration", "constructor_declaration"},
                   None),
    "variable_declaration": ({"local_variable_declaration", "field_declaration"}, None),
    "constant_declaration": (set(), _java_is_constant),
    "type_declaration": (_JAVA_TYPE_DECLS, None),
    "function_declaration": ({"method_declaration", "constructor_declaration"}, None),
    "method_declaration": ({"method_declaration", "constructor_declaration"}, None),
    "class_declaration": ({"class_declaration", "record_declaration"}, None),
    "interface_declaration": ({"interface_declaration", "annotation_type_declaration"}, None),
    "struct_declaration": ({"record_declaration"}, None),
    "enum_declaration": ({"enum_declaration"}, None),
    "field_declaration": ({"field_declaration", "constant_declaration"}, None),
    "type": (_JAVA_TYPES, None),
    "generic_type": ({"generic_type"}, None),
    "parameter": ({"formal_parameter", "spread_parameter", "receiver_parameter",
                   "catch_formal_parameter"}, None),
    "argument": (set(), _named_child_of({"argument_list"})),
    "block": ({"block", "class_body", "interface_body", "enum_body", "constructor_body",
               "switch_block", "annotation_type_body"}, None),
    "statement": (_JAVA_STATEMENTS, None),
    "return_statement": ({"return_statement"}, None),
    "throw_statement": ({"throw_statement"}, None),
    "break_statement": ({"break_statement"}, None),
    "continue_statement": ({"continue_statement"}, None),
    "if_statement": ({"if_statement"}, None),
    "else_clause": (set(), _is_field_of("if_statement", "alternative")),
    "switch_statement": ({"switch_expression"}, None),
    "case_clause": ({"switch_block_statement_group", "switch_rule"}, None),
    "for_statement": ({"for_statement", "enhanced_for_statement"}, None),
    "while_statement": ({"while_statement"}, None),
    "do_while_statement": ({"do_statement"}, None),
    "try_statement": ({"try_statement", "try_with_resources_statement"}, None),
    "catch_clause": ({"catch_clause"}, None),
    "finally_clause": ({"finally_clause"}, None),
    "expression": (_JAVA_EXPRESSIONS, None),
    "assignment_expression": ({"assignment_expression"}, None),
    "call_expression": ({"method_invocation", "object_creation_expression"}, None),
    "member_expression": ({"field_access"}, None),
    "subscript_expression": ({"array_access"}, None),
    "binary_expression": ({"binary_expression"}, None),
    "unary_expression": ({"unary_expression", "update_expression"}, None),
    "conditional_expression": ({"ternary_expression"}, None),
    "literal": (_JAVA_LITERALS, None),
    "string_literal": (_JAVA_LITERAL_STR, None),
    "numeric_literal": (_JAVA_LITERAL_NUM, None),
    "boolean_literal": (_JAVA_LITERAL_BOOL, None),
    "null_literal": (_JAVA_LITERAL_NULL, None),
    "array_literal": (_JAVA_LITERAL_ARR, None),
    "object_literal": (set(), None),
    "annotation": ({"annotation", "marker_annotation"}, None),
    "decorator": (set(), None),
    "attribute": (set(), None),
    "access_modifier": (set(), lambda n: not n.is_named and _parent_type(n) == "modifiers"
                        and n.type in ("public", "private", "protected")),
    "operator": (set(), lambda n: not n.is_named and n.type in _C_LIKE_OPERATORS
                 and _parent_type(n) not in ("type_arguments", "type_parameters")),
    "identifier": ({"identifier", "type_identifier"}, None),
    "comment": ({"line_comment", "block_comment"}, None),
}

# --------------------------------------------------------------------------
# Go
# --------------------------------------------------------------------------

_GO_LITERAL_STR = {"interpreted_string_literal", "raw_string_literal", "rune_literal"}
_GO_LITERAL_NUM = {"int_literal", "float_literal", "imaginary_literal"}
_GO_LITERAL_BOOL = {"true", "false"}
_GO_LITERAL_NULL = {"nil"}
_GO_LITERALS = (_GO_LITERAL_STR | _GO_LITERAL_NUM | _GO_LITERAL_BOOL | _GO_LITERAL_NULL
                | {"composite_literal", "func_literal", "iota"})
_GO_DECLS = {"function_declaration", "method_declaration", "type_declaration",
             "var_declaration", "const_declaration", "short_var_declaration"}
_GO_STATEMENTS = {
    "expression_statement", "send_statement", "inc_statement", "dec_statement",
    "assignment_statement", "short_var_declaration", "return_statement", "go_statement",
    "defer_statement", "if_statement", "for_statement", "expression_switch_statement",
    "type_switch_statement", "select_statement", "labeled_statement",
    "fallthrough_statement", "break_statement", "continue_statement", "goto_statement",
    "block", "empty_statement", "var_declaration", "const_declaration", "type_declaration",
}
_GO_EXPRESSIONS = {
    "call_expression", "selector_expression", "index_expression", "slice_expression",
    "type_assertion_expression", "type_conversion_expression", "binary_expression",
    "unary_expression", "parenthesized_expression", "identifier",
    "type_instantiation_expression",
} | _GO_LITERALS
_GO_TYPES = {"type_identifier", "qualified_type", "generic_type", "pointer_type",
             "slice_type", "map_type", "array_type", "channel_type", "function_type",
             "struct_type", "interface_type", "implicit_length_array_type",
             "parenthesized_type", "negated_type"}
_GO_ARRAY_TYPES = {"slice_type", "array_type", "implicit_length_array_type"}


def _go_type_spec_of(kind: str) -> Predicate:
    def pred(node: Node) -> bool:
        if node.type != "type_spec":
            return False
        t = node.child_by_field_name("type")
        return t is not None and t.type == kind
    return pred


def _go_composite(array: bool) -> Predicate:
    def pred(node: Node) -> bool:
        if node.type != "composite_literal":
            return False
        t = node.child_by_field_name("type")
        return (t is not None and t.type in _GO_ARRAY_TYPES) == array
    return pred


GO: Dict[str, Tuple[Set[str], Optional[Predicate]]] = {
    "program": ({"source_file"}, None),
    "module": ({"source_file"}, None),
    "namespace": ({"package_clause"}, None),
    "import": ({"import_declaration"}, None),
    "export": (set(), None),
    "declaration": (_GO_DECLS, None),
    "definition": ({"function_declaration", "method_declaration", "type_spec",
                    "type_alias"}, None),
    "variable_declaration": ({"var_declaration", "short_var_declaration"}, None),
    "constant_declaration": ({"const_declaration"}, None),
    "type_declaration": ({"type_declaration"}, None),
    "function_declaration": ({"function_declaration", "method_declaration"}, None),
    "method_declaration": ({"method_declaration", "method_elem"}, None),
    "class_declaration": (set(), None),
    "interface_declaration": (set(), _go_type_spec_of("interface_type")),
    "struct_declaration": (set(), _go_type_spec_of("struct_type")),
    "enum_declaration": (set(), None),
    "field_declaration": ({"field_declaration"}, None),
    "type": (_GO_TYPES, None),
    "generic_type": ({"generic_type"}, None),
    "parameter": ({"parameter_declaration", "variadic_parameter_declaration"}, None),
    "argument": (set(), _named_child_of({"argument_list"})),
    "block": ({"block", "field_declaration_list"}, None),
    "statement": (_GO_STATEMENTS, None),
    "return_statement": ({"return_statement"}, None),
    "throw_statement": (set(), None),
    "break_statement": ({"break_statement"}, None),
    "continue_statement": ({"continue_statement"}, None),
    "if_statement": ({"if_statement"}, None),
    "else_clause": (set(), _is_field_of("if_statement", "alternative")),
    "switch_statement": ({"expression_switch_statement", "type_switch_statement",
                          "select_statement"}, None),
    "case_clause": ({"expression_case", "type_case", "default_case", "communication_case"},
                    None),
    "for_statement": ({"for_statement"}, None),
    "while_statement": (set(), None),
    "do_while_statement": (set(), None),
    "try_statement": (set(), None),
    "catch_clause": (set(), None),
    "finally_clause": (set(), None),
    "expression": (_GO_EXPRESSIONS, None),
    "assignment_expression": ({"assignment_statement", "short_var_declaration",
                               "inc_statement", "dec_statement"}, None),
    "call_expression": ({"call_expression"}, None),
    "member_expression": ({"selector_expression"}, None),
    "subscript_expression": ({"index_expression", "slice_expression"}, None),
    "binary_expression": ({"binary_expression"}, None),
    "unary_expression": ({"unary_expression"}, None),
    "conditional_expression": (set(), None),
    "literal": (_GO_LITERALS, None),
    "string_literal": (_GO_LITERAL_STR, None),
    "numeric_literal": (_GO_LITERAL_NUM, None),
    "boolean_literal": (_GO_LITERAL_BOOL, None),
    "null_literal": (_GO_LITERAL_NULL, None),
    "array_literal": (set(), _go_composite(True)),
    "object_literal": (set(), _go_composite(False)),
    "annotation": (set(), None),
    "decorator": (set(), None),
    "attribute": (set(), None),
    "access_modifier": (set(), None),
    "operator": (set(), lambda n: not n.is_named and n.type in _C_LIKE_OPERATORS
                 and _parent_type(n) not in ("type_arguments", "type_parameter_list")),
    "identifier": ({"identifier", "field_identifier", "type_identifier",
                    "package_identifier"}, None),
    "comment": ({"comment"}, None),
}

# --------------------------------------------------------------------------
# Haskell
# --------------------------------------------------------------------------

_HS_LITERAL_STR = {"string", "char"}
_HS_LITERAL_NUM = {"integer", "float"}
_HS_LITERAL_ARR = {"list", "empty_list"}
_HS_DECLS = {"function", "bind", "signature", "data_type", "newtype", "type_synomym",
             "class", "instance", "type_family", "data_family", "type_instance",
             "data_instance", "deriving_instance", "foreign_import", "foreign_export",
             "fixity", "pattern_synonym", "kind_signature", "role_annotation"}
_HS_EXPRESSIONS = {
    "apply", "infix", "lambda", "lambda_case", "let_in", "conditional", "multi_way_if",
    "case", "do", "parens", "tuple", "list", "empty_list", "record", "projection",
    "negation", "left_section", "right_section", "list_comprehension",
    "arithmetic_sequence", "variable", "constructor", "qualified", "unit",
    "string", "char", "integer", "float", "quasiquote",
}
_HS_TYPE_PARENTS = {"signature", "type_synomym", "field", "annotated"}
_HS_TOP = {"declarations", "class_declarations", "instance_declarations"}


def _hs_is_boolean(node: Node) -> bool:
    return node.type == "constructor" and _text(node) in ("True", "False")


def _hs_is_method(node: Node) -> bool:
    return (node.type in ("function", "bind", "signature")
            and _parent_type(node) in ("class_declarations", "instance_declarations"))


def _hs_is_struct(node: Node) -> bool:
    return node.type in ("data_type", "newtype") and any(
        n.type == "record" for n in _walk(node))


def _hs_is_type(node: Node) -> bool:
    p = node.parent
    return p is not None and p.type in _HS_TYPE_PARENTS and _is_field_of(p.type, "type")(node)


HASKELL: Dict[str, Tuple[Set[str], Optional[Predicate]]] = {
    "program": ({"haskell"}, None),
    "module": ({"haskell"}, None),
    "namespace": ({"header"}, None),
    "import": ({"import"}, None),
    "export": ({"export", "module_export"}, None),
    "declaration": (_HS_DECLS, None),
    "definition": ({"function", "bind", "data_type", "newtype", "class", "instance"}, None),
    "variable_declaration": (set(), lambda n: n.type == "bind"
                             and _parent_type(n) not in _HS_TOP),
    "constant_declaration": (set(), None),
    "type_declaration": ({"data_type", "newtype", "type_synomym", "type_family",
                          "data_family"}, None),
    "function_declaration": ({"function"}, lambda n: n.type == "bind"
                             and _parent_type(n) in _HS_TOP),
    "method_declaration": (set(), _hs_is_method),
    "class_declaration": ({"class"}, None),
    "interface_declaration": ({"class"}, None),
    "struct_declaration": (set(), _hs_is_struct),
    "enum_declaration": (set(), lambda n: n.type == "data_type" and not _hs_is_struct(n)),
    "field_declaration": ({"field"}, None),
    "type": (set(), _hs_is_type),
    "generic_type": (set(), lambda n: n.type == "apply" and _hs_is_type(n)),
    "parameter": (set(), _named_child_of({"patterns"})),
    "argument": (set(), _is_field_of("apply", "argument")),
    "block": ({"do", "local_binds", "class_declarations", "instance_declarations",
               "alternatives"}, None),
    "statement": (set(), _named_child_of({"do"})),
    "return_statement": (set(), None),
    "throw_statement": (set(), None),
    "break_statement": (set(), None),
    "continue_statement": (set(), None),
    "if_statement": ({"conditional", "multi_way_if"}, None),
    "else_clause": (set(), _is_field_of("conditional", "else")),
    "switch_statement": ({"case", "lambda_case"}, None),
    "case_clause": ({"alternative"}, None),
    "for_statement": (set(), None),
    "while_statement": (set(), None),
    "do_while_statement": (set(), None),
    "try_statement": (set(), None),
    "catch_clause": (set(), None),
    "finally_clause": (set(), None),
    "expression": (_HS_EXPRESSIONS, None),
    "assignment_expression": (set(), None),
    "call_expression": ({"apply"}, None),
    "member_expression": ({"projection"}, None),
    "subscript_expression": (set(), None),
    "binary_expression": ({"infix"}, None),
    "unary_expression": ({"negation"}, None),
    "conditional_expression": ({"conditional", "multi_way_if"}, None),
    "literal": (_HS_LITERAL_STR | _HS_LITERAL_NUM, _hs_is_boolean),
    "string_literal": (_HS_LITERAL_STR, None),
    "numeric_literal": (_HS_LITERAL_NUM, None),
    "boolean_literal": (set(), _hs_is_boolean),
    "null_literal": (set(), None),
    "array_literal": (_HS_LITERAL_ARR, None),
    "object_literal": ({"record"}, None),
    "annotation": ({"signature"}, None),
    "decorator": (set(), None),
    "attribute": ({"pragma"}, None),
    "access_modifier": (set(), None),
    "operator": ({"operator", "constructor_operator"}, None),
    "identifier": ({"variable", "constructor", "name", "module_id", "field_name"}, None),
    "comment": ({"comment", "haddock"}, None),
}

TABLES = {"python": PYTHON, "javascript": JAVASCRIPT, "cpp": CPP, "rust": RUST,
          "java": JAVA, "go": GO, "haskell": HASKELL}

for _table in TABLES.values():
    assert set(_table) == set(SELECTOR_NAMES)


def _walk(root: Node) -> Iterator[Node]:
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


_NAMED_ONLY_LANGUAGES = {"rust", "java", "go", "haskell"}


def find_selector_matches(selector: str, language: str, root: Node) -> List[Tuple[int, int]]:
    """Return sorted, de-duplicated (start_byte, end_byte) spans of matching nodes."""
    types, pred = TABLES[language][selector]
    if not types and pred is None:
        return []
    # In the newer grammars keyword tokens may share a name with node types
    # (e.g. Haskell's "import"), so type-based matches require named nodes.
    named_only = language in _NAMED_ONLY_LANGUAGES
    spans = set()
    for node in _walk(root):
        if ((node.type in types and (node.is_named or not named_only))
                or (pred is not None and pred(node))):
            if node.end_byte > node.start_byte:
                spans.add((node.start_byte, node.end_byte))
    return sorted(spans)
