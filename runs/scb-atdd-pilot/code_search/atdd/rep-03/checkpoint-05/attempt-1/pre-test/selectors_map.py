"""Mapping of language-neutral selector names to tree-sitter node types.

Each selector maps, per language, to a set of grammar node types.  Composite
selectors (``statement``, ``expression``, ``declaration`` ...) are unions of
more specific ones.
"""
from __future__ import annotations

from typing import Dict, FrozenSet, Iterator

_PY, _JS, _CPP = "python", "javascript", "cpp"


def _m(py=(), js=(), cpp=()) -> Dict[str, FrozenSet[str]]:
    return {_PY: frozenset(py), _JS: frozenset(js), _CPP: frozenset(cpp)}


_BASE: Dict[str, Dict[str, FrozenSet[str]]] = {
    "program": _m(["module"], ["program"], ["translation_unit"]),
    "module": _m(["module"], ["program"], ["translation_unit"]),
    "namespace": _m([], [], ["namespace_definition"]),
    "import": _m(
        ["import_statement", "import_from_statement", "future_import_statement"],
        ["import_statement"],
        ["preproc_include", "using_declaration"],
    ),
    "export": _m([], ["export_statement"], []),
    "variable_declaration": _m(
        [],
        ["variable_declaration", "lexical_declaration"],
        ["declaration"],
    ),
    "constant_declaration": _m([], [], []),  # filled in dynamically (see below)
    "type_declaration": _m(
        ["type_alias_statement"], [], ["type_definition", "alias_declaration"]
    ),
    "function_declaration": _m(
        ["function_definition"],
        ["function_declaration", "generator_function_declaration"],
        ["function_definition"],
    ),
    "method_declaration": _m([], ["method_definition"], []),
    "class_declaration": _m(
        ["class_definition"], ["class_declaration"], ["class_specifier"]
    ),
    "interface_declaration": _m([], [], []),
    "struct_declaration": _m([], [], ["struct_specifier", "union_specifier"]),
    "enum_declaration": _m([], [], ["enum_specifier"]),
    "field_declaration": _m(
        [], ["field_definition"], ["field_declaration"]
    ),
    "type": _m(
        ["type"],
        [],
        ["primitive_type", "type_identifier", "qualified_identifier_type",
         "sized_type_specifier", "template_type", "type_descriptor"],
    ),
    "generic_type": _m(["generic_type"], [], ["template_type"]),
    "parameter": _m(
        ["default_parameter", "typed_parameter", "typed_default_parameter",
         "list_splat_pattern", "dictionary_splat_pattern"],
        ["assignment_pattern", "rest_pattern"],
        ["parameter_declaration", "optional_parameter_declaration",
         "variadic_parameter_declaration"],
    ),
    "argument": _m(["keyword_argument"], [], []),
    "block": _m(["block"], ["statement_block"], ["compound_statement"]),
    "return_statement": _m(["return_statement"], ["return_statement"], ["return_statement"]),
    "throw_statement": _m(["raise_statement"], ["throw_statement"], ["throw_statement"]),
    "break_statement": _m(["break_statement"], ["break_statement"], ["break_statement"]),
    "continue_statement": _m(
        ["continue_statement"], ["continue_statement"], ["continue_statement"]
    ),
    "if_statement": _m(["if_statement"], ["if_statement"], ["if_statement"]),
    "else_clause": _m(["else_clause", "elif_clause"], ["else_clause"], ["else_clause"]),
    "switch_statement": _m(["match_statement"], ["switch_statement"], ["switch_statement"]),
    "case_clause": _m(["case_clause"], ["switch_case", "switch_default"], ["case_statement"]),
    "for_statement": _m(
        ["for_statement"],
        ["for_statement", "for_in_statement"],
        ["for_statement", "for_range_loop"],
    ),
    "while_statement": _m(["while_statement"], ["while_statement"], ["while_statement"]),
    "do_while_statement": _m([], ["do_statement"], ["do_statement"]),
    "try_statement": _m(["try_statement"], ["try_statement"], ["try_statement"]),
    "catch_clause": _m(["except_clause", "except_group_clause"], ["catch_clause"], ["catch_clause"]),
    "finally_clause": _m(["finally_clause"], ["finally_clause"], []),
    "assignment_expression": _m(
        ["assignment", "augmented_assignment", "named_expression"],
        ["assignment_expression", "augmented_assignment_expression"],
        ["assignment_expression"],
    ),
    "call_expression": _m(["call"], ["call_expression", "new_expression"], ["call_expression"]),
    "member_expression": _m(["attribute"], ["member_expression"], ["field_expression"]),
    "subscript_expression": _m(["subscript"], ["subscript_expression"], ["subscript_expression"]),
    "binary_expression": _m(
        ["binary_operator", "boolean_operator", "comparison_operator"],
        ["binary_expression"],
        ["binary_expression"],
    ),
    "unary_expression": _m(
        ["unary_operator", "not_operator"],
        ["unary_expression", "update_expression"],
        ["unary_expression", "update_expression", "pointer_expression"],
    ),
    "conditional_expression": _m(
        ["conditional_expression"], ["ternary_expression"], ["conditional_expression"]
    ),
    "string_literal": _m(
        ["string", "concatenated_string"],
        ["string", "template_string"],
        ["string_literal", "raw_string_literal", "char_literal", "concatenated_string"],
    ),
    "numeric_literal": _m(["integer", "float"], ["number"], ["number_literal"]),
    "boolean_literal": _m(["true", "false"], ["true", "false"], ["true", "false"]),
    "null_literal": _m(["none"], ["null", "undefined"], ["null", "nullptr"]),
    "array_literal": _m(["list", "tuple", "set"], ["array"], ["initializer_list"]),
    "object_literal": _m(["dictionary"], ["object"], []),
    "decorator": _m(["decorator"], ["decorator"], []),
    "annotation": _m(["type"], [], []),
    "attribute": _m([], [], ["attribute_declaration", "attribute"]),
    "access_modifier": _m([], [], ["access_specifier"]),
    "operator": _m([], [], ["operator_name"]),
    "identifier": _m(
        ["identifier"],
        ["identifier", "property_identifier", "shorthand_property_identifier"],
        ["identifier", "field_identifier", "type_identifier", "namespace_identifier"],
    ),
    "comment": _m(["comment"], ["comment"], ["comment"]),
}


def _union(*names: str) -> Dict[str, FrozenSet[str]]:
    return {
        lang: frozenset().union(*(_BASE[n][lang] for n in names))
        for lang in (_PY, _JS, _CPP)
    }


_BASE["literal"] = _union(
    "string_literal", "numeric_literal", "boolean_literal", "null_literal",
    "array_literal", "object_literal",
)
_BASE["definition"] = _union(
    "function_declaration", "method_declaration", "class_declaration",
    "struct_declaration", "enum_declaration", "namespace",
)
_BASE["declaration"] = _union(
    "definition", "variable_declaration", "type_declaration", "field_declaration",
)
_BASE["expression"] = _union(
    "assignment_expression", "call_expression", "member_expression",
    "subscript_expression", "binary_expression", "unary_expression",
    "conditional_expression", "literal",
)
_BASE["expression"] = {
    lang: types | {
        _PY: {"lambda", "await", "parenthesized_expression", "list_comprehension",
              "dictionary_comprehension", "set_comprehension", "generator_expression"},
        _JS: {"arrow_function", "function_expression", "await_expression",
              "parenthesized_expression", "sequence_expression"},
        _CPP: {"lambda_expression", "cast_expression", "parenthesized_expression",
               "sizeof_expression", "new_expression", "delete_expression"},
    }[lang]
    for lang, types in _BASE["expression"].items()
}
_BASE["statement"] = {
    lang: frozenset().union(
        *(
            _BASE[n][lang]
            for n in (
                "return_statement", "throw_statement", "break_statement",
                "continue_statement", "if_statement", "switch_statement",
                "for_statement", "while_statement", "do_while_statement",
                "try_statement", "import", "export",
            )
        ),
        {
            _PY: {"expression_statement", "pass_statement", "assert_statement",
                  "delete_statement", "global_statement", "nonlocal_statement",
                  "with_statement", "function_definition", "class_definition",
                  "decorated_definition"},
            _JS: {"expression_statement", "lexical_declaration", "variable_declaration",
                  "function_declaration", "class_declaration", "empty_statement",
                  "labeled_statement", "debugger_statement", "statement_block"},
            _CPP: {"expression_statement", "declaration", "compound_statement",
                   "goto_statement", "labeled_statement"},
        }[lang],
    )
    for lang in (_PY, _JS, _CPP)
}

SELECTORS = frozenset(_BASE)


def _is_const_declaration(node, lang: str) -> bool:
    if lang == _JS:
        return node.type == "lexical_declaration" and node.child(0) is not None \
            and node.child(0).type == "const"
    if lang == _CPP:
        if node.type not in ("declaration", "field_declaration"):
            return False
        return any(
            c.type == "type_qualifier" and c.text in (b"const", b"constexpr")
            for c in node.children
        )
    return False


def _matches(selector: str, node, lang: str) -> bool:
    if selector == "constant_declaration":
        return _is_const_declaration(node, lang)
    if selector == "variable_declaration" and lang == _PY:
        # Python has no declarations; treat top-level assignments statements
        # as variable declarations.
        return node.type == "expression_statement" and node.named_child_count == 1 \
            and node.named_children[0].type == "assignment"
    if selector == "parameter" and node.type == "identifier" and node.parent is not None \
            and node.parent.type in ("parameters", "lambda_parameters", "formal_parameters"):
        return True
    return node.type in _BASE[selector][lang]


def find_nodes(selector: str, tree, lang: str) -> Iterator:
    """Yield all nodes (pre-order) of the tree matching the selector."""
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.end_byte > node.start_byte and _matches(selector, node, lang):
            yield node
        stack.extend(reversed(node.children))
