"""Mapping of language-neutral selector names to tree-sitter node types.

Each selector maps, per language, to a set of grammar node types.  Composite
selectors (``statement``, ``expression``, ``declaration`` ...) are unions of
more specific ones.
"""
from __future__ import annotations

from typing import Dict, FrozenSet, Iterator

_PY, _JS, _CPP = "python", "javascript", "cpp"
_RS, _JAVA, _GO, _HS = "rust", "java", "go", "haskell"
LANGUAGES = (_PY, _JS, _CPP, _RS, _JAVA, _GO, _HS)


def _m(py=(), js=(), cpp=()) -> Dict[str, FrozenSet[str]]:
    return {_PY: frozenset(py), _JS: frozenset(js), _CPP: frozenset(cpp),
            _RS: frozenset(), _JAVA: frozenset(), _GO: frozenset(), _HS: frozenset()}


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


# Node types for Rust, Java, Go and Haskell: selector -> (rust, java, go, haskell).
_NEW: Dict[str, tuple] = {
    "program": (["source_file"], ["program"], ["source_file"], ["haskell"]),
    "module": (["source_file", "mod_item"], ["program"], ["source_file"], ["haskell"]),
    "namespace": (["mod_item"], ["package_declaration"], ["package_clause"], ["header"]),
    "import": (["use_declaration", "extern_crate_declaration"], ["import_declaration"],
               ["import_declaration"], ["import"]),
    "export": ([], [], [], ["exports"]),
    "variable_declaration": (["let_declaration", "static_item"],
                             ["local_variable_declaration"],
                             ["var_declaration", "short_var_declaration"], []),
    "constant_declaration": (["const_item"], [], ["const_declaration"], []),
    "type_declaration": (["type_item"], [], ["type_declaration"],
                         ["type_synomym", "newtype", "data_type", "type_family"]),
    "function_declaration": (["function_item", "function_signature_item"], [],
                             ["function_declaration"], ["function", "bind", "signature"]),
    "method_declaration": ([], ["method_declaration", "constructor_declaration"],
                           ["method_declaration"], []),
    "class_declaration": (["impl_item"], ["class_declaration", "record_declaration"],
                          [], ["class", "instance"]),
    "interface_declaration": (["trait_item"],
                              ["interface_declaration", "annotation_type_declaration"],
                              ["interface_type"], ["class"]),
    "struct_declaration": (["struct_item", "union_item"], ["record_declaration"],
                           ["struct_type"], []),
    "enum_declaration": (["enum_item"], ["enum_declaration"], [], ["data_type"]),
    "field_declaration": (["field_declaration"], ["field_declaration"],
                          ["field_declaration"], ["field"]),
    "type": (["primitive_type", "type_identifier", "generic_type", "scoped_type_identifier",
              "reference_type", "pointer_type", "array_type", "tuple_type", "function_type"],
             ["integral_type", "floating_point_type", "boolean_type", "void_type",
              "type_identifier", "generic_type", "array_type", "scoped_type_identifier"],
             ["type_identifier", "qualified_type", "pointer_type", "slice_type", "map_type",
              "array_type", "channel_type", "function_type", "generic_type"],
             []),
    "generic_type": (["generic_type"], ["generic_type"], ["generic_type"], []),
    "parameter": (["parameter", "self_parameter", "variadic_parameter"],
                  ["formal_parameter", "spread_parameter"],
                  ["parameter_declaration", "variadic_parameter_declaration"], []),
    "argument": ([], [], [], []),
    "block": (["block"], ["block"], ["block"], []),
    "return_statement": (["return_expression"], ["return_statement"],
                         ["return_statement"], []),
    "throw_statement": ([], ["throw_statement"], [], []),
    "break_statement": (["break_expression"], ["break_statement"], ["break_statement"], []),
    "continue_statement": (["continue_expression"], ["continue_statement"],
                           ["continue_statement"], []),
    "if_statement": (["if_expression"], ["if_statement"], ["if_statement"],
                     ["conditional", "multi_way_if"]),
    "else_clause": (["else_clause"], [], [], []),
    "switch_statement": (["match_expression"], ["switch_expression"],
                         ["expression_switch_statement", "type_switch_statement",
                          "select_statement"], ["case", "lambda_case"]),
    "case_clause": (["match_arm"], ["switch_block_statement_group", "switch_rule"],
                    ["expression_case", "default_case", "type_case", "communication_case"],
                    ["alternative"]),
    "for_statement": (["for_expression"], ["for_statement", "enhanced_for_statement"],
                      ["for_statement"], []),
    "while_statement": (["while_expression", "loop_expression"], ["while_statement"],
                        [], []),
    "do_while_statement": ([], ["do_statement"], [], []),
    "try_statement": ([], ["try_statement", "try_with_resources_statement"], [], []),
    "catch_clause": ([], ["catch_clause"], [], []),
    "finally_clause": ([], ["finally_clause"], [], []),
    "assignment_expression": (["assignment_expression", "compound_assignment_expr"],
                              ["assignment_expression"], ["assignment_statement"], []),
    "call_expression": (["call_expression", "macro_invocation"],
                        ["method_invocation", "object_creation_expression"],
                        ["call_expression"], ["apply"]),
    "member_expression": (["field_expression"], ["field_access"],
                          ["selector_expression"], ["projection"]),
    "subscript_expression": (["index_expression"], ["array_access"],
                             ["index_expression", "slice_expression"], []),
    "binary_expression": (["binary_expression"], ["binary_expression"],
                          ["binary_expression"], ["infix"]),
    "unary_expression": (["unary_expression", "reference_expression"],
                         ["unary_expression", "update_expression"],
                         ["unary_expression", "inc_statement", "dec_statement"],
                         ["negation"]),
    "conditional_expression": ([], ["ternary_expression"], [], ["conditional"]),
    "string_literal": (["string_literal", "raw_string_literal", "char_literal"],
                       ["string_literal", "character_literal"],
                       ["interpreted_string_literal", "raw_string_literal", "rune_literal"],
                       ["string", "char"]),
    "numeric_literal": (["integer_literal", "float_literal"],
                        ["decimal_integer_literal", "hex_integer_literal",
                         "octal_integer_literal", "binary_integer_literal",
                         "decimal_floating_point_literal", "hex_floating_point_literal"],
                        ["int_literal", "float_literal", "imaginary_literal"],
                        ["integer", "float"]),
    "boolean_literal": (["boolean_literal"], ["true", "false"], ["true", "false"], []),
    "null_literal": ([], ["null_literal"], ["nil"], []),
    "array_literal": (["array_expression", "tuple_expression"], ["array_initializer"],
                      ["composite_literal"], ["list", "tuple"]),
    "object_literal": (["struct_expression"], [], [], ["record"]),
    "decorator": (["attribute_item"], ["annotation", "marker_annotation"], [], []),
    "annotation": (["attribute_item", "inner_attribute_item"],
                   ["annotation", "marker_annotation"], [], ["signature"]),
    "attribute": (["attribute_item", "inner_attribute_item"], [], [], ["pragma"]),
    "access_modifier": (["visibility_modifier"], ["modifiers"], [], []),
    "operator": ([], [], [], ["operator"]),
    "identifier": (["identifier", "field_identifier", "type_identifier"],
                   ["identifier", "type_identifier"],
                   ["identifier", "field_identifier", "type_identifier",
                    "package_identifier"],
                   ["variable", "constructor", "name"]),
    "comment": (["line_comment", "block_comment"], ["line_comment", "block_comment"],
                ["comment"], ["comment", "haddock"]),
}
for _sel, (_rs, _java, _go, _hs) in _NEW.items():
    _BASE[_sel].update({_RS: frozenset(_rs), _JAVA: frozenset(_java),
                        _GO: frozenset(_go), _HS: frozenset(_hs)})


def _union(*names: str) -> Dict[str, FrozenSet[str]]:
    return {
        lang: frozenset().union(*(_BASE[n][lang] for n in names))
        for lang in LANGUAGES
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
        _RS: {"closure_expression", "await_expression", "try_expression",
              "parenthesized_expression", "type_cast_expression", "if_expression",
              "match_expression", "block"},
        _JAVA: {"lambda_expression", "cast_expression", "parenthesized_expression",
                "instanceof_expression", "method_reference", "switch_expression"},
        _GO: {"func_literal", "parenthesized_expression", "type_assertion_expression",
              "type_conversion_expression"},
        _HS: {"lambda", "let_in", "case", "do", "parens", "list_comprehension",
              "left_section", "right_section", "variable", "constructor"},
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
            _RS: {"expression_statement", "let_declaration", "empty_statement"},
            _JAVA: {"expression_statement", "local_variable_declaration", "block",
                    "labeled_statement", "assert_statement", "synchronized_statement",
                    "yield_statement"},
            _GO: {"expression_statement", "var_declaration", "short_var_declaration",
                  "const_declaration", "type_declaration", "assignment_statement",
                  "inc_statement", "dec_statement", "send_statement", "go_statement",
                  "defer_statement", "goto_statement", "labeled_statement",
                  "fallthrough_statement", "empty_statement", "block"},
            _HS: {"bind", "function", "signature", "exp", "let"},
        }[lang],
    )
    for lang in LANGUAGES
}

SELECTORS = frozenset(_BASE)


def _is_const_declaration(node, lang: str) -> bool:
    if lang == _JS:
        return node.type == "lexical_declaration" and node.child(0) is not None \
            and node.child(0).type == "const"
    if lang == _RS:
        return node.type == "const_item"
    if lang == _GO:
        return node.type == "const_declaration"
    if lang == _JAVA:
        if node.type not in ("local_variable_declaration", "field_declaration"):
            return False
        return any(
            c.type == "modifiers" and any(m.type == "final" for m in c.children)
            for c in node.children
        )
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
