"""Generic AST node-type selectors mapped onto tree-sitter grammars."""
from pattern_match import get_parser

SELECTOR_TYPES = [
    "program", "module", "namespace", "import", "export", "declaration", "definition",
    "variable_declaration", "constant_declaration", "type_declaration",
    "function_declaration", "method_declaration", "class_declaration",
    "interface_declaration", "struct_declaration", "enum_declaration",
    "field_declaration", "type", "generic_type", "parameter", "argument", "block",
    "statement", "return_statement", "throw_statement", "break_statement",
    "continue_statement", "if_statement", "else_clause", "switch_statement",
    "case_clause", "for_statement", "while_statement", "do_while_statement",
    "try_statement", "catch_clause", "finally_clause", "expression",
    "assignment_expression", "call_expression", "member_expression",
    "subscript_expression", "binary_expression", "unary_expression",
    "conditional_expression", "literal", "string_literal", "numeric_literal",
    "boolean_literal", "null_literal", "array_literal", "object_literal",
    "annotation", "decorator", "attribute", "access_modifier", "operator",
    "identifier", "comment",
]
SELECTOR_SET = set(SELECTOR_TYPES)

# Simple type-name mappings: selector -> language -> set of tree-sitter node types.
_S = {
    "program": {"python": {"module"}, "javascript": {"program"}, "cpp": {"translation_unit"}},
    "module": {"python": {"module"}, "javascript": {"program"}, "cpp": {"translation_unit"}},
    "namespace": {"cpp": {"namespace_definition"}},
    "import": {
        "python": {"import_statement", "import_from_statement", "future_import_statement"},
        "javascript": {"import_statement"},
        "cpp": {"preproc_include"},
    },
    "export": {"javascript": {"export_statement"}},
    "type_declaration": {
        "python": {"type_alias_statement"},
        "cpp": {"type_definition", "alias_declaration"},
    },
    "function_declaration": {
        "python": {"function_definition"},
        "javascript": {"function_declaration", "generator_function_declaration"},
        "cpp": {"function_definition"},
    },
    "class_declaration": {
        "python": {"class_definition"},
        "javascript": {"class_declaration"},
        "cpp": {"class_specifier"},
    },
    "struct_declaration": {"cpp": {"struct_specifier", "union_specifier"}},
    "enum_declaration": {"cpp": {"enum_specifier"}},
    "field_declaration": {"javascript": {"field_definition"}, "cpp": {"field_declaration"}},
    "generic_type": {"python": {"generic_type"}, "cpp": {"template_type"}},
    "block": {"python": {"block"}, "javascript": {"statement_block"}, "cpp": {"compound_statement"}},
    "return_statement": {
        "python": {"return_statement"}, "javascript": {"return_statement"},
        "cpp": {"return_statement", "co_return_statement"},
    },
    "throw_statement": {
        "python": {"raise_statement"}, "javascript": {"throw_statement"},
        "cpp": {"throw_statement"},
    },
    "break_statement": {l: {"break_statement"} for l in ("python", "javascript", "cpp")},
    "continue_statement": {l: {"continue_statement"} for l in ("python", "javascript", "cpp")},
    "if_statement": {l: {"if_statement"} for l in ("python", "javascript", "cpp")},
    "else_clause": {l: {"else_clause"} for l in ("python", "javascript", "cpp")},
    "switch_statement": {
        "python": {"match_statement"}, "javascript": {"switch_statement"},
        "cpp": {"switch_statement"},
    },
    "case_clause": {
        "python": {"case_clause"}, "javascript": {"switch_case", "switch_default"},
        "cpp": {"case_statement"},
    },
    "for_statement": {
        "python": {"for_statement"}, "javascript": {"for_statement", "for_in_statement"},
        "cpp": {"for_statement", "for_range_loop"},
    },
    "while_statement": {l: {"while_statement"} for l in ("python", "javascript", "cpp")},
    "do_while_statement": {"javascript": {"do_statement"}, "cpp": {"do_statement"}},
    "try_statement": {
        "python": {"try_statement"}, "javascript": {"try_statement"},
        "cpp": {"try_statement", "seh_try_statement"},
    },
    "catch_clause": {
        "python": {"except_clause", "except_group_clause"},
        "javascript": {"catch_clause"}, "cpp": {"catch_clause", "seh_except_clause"},
    },
    "finally_clause": {
        "python": {"finally_clause"}, "javascript": {"finally_clause"},
        "cpp": {"seh_finally_clause"},
    },
    "assignment_expression": {
        "python": {"assignment", "augmented_assignment", "named_expression"},
        "javascript": {"assignment_expression", "augmented_assignment_expression"},
        "cpp": {"assignment_expression"},
    },
    "call_expression": {"python": {"call"}, "javascript": {"call_expression"},
                        "cpp": {"call_expression"}},
    "member_expression": {"python": {"attribute"}, "javascript": {"member_expression"},
                          "cpp": {"field_expression"}},
    "subscript_expression": {"python": {"subscript"}, "javascript": {"subscript_expression"},
                             "cpp": {"subscript_expression"}},
    "binary_expression": {
        "python": {"binary_operator", "boolean_operator", "comparison_operator"},
        "javascript": {"binary_expression"}, "cpp": {"binary_expression"},
    },
    "unary_expression": {
        "python": {"unary_operator", "not_operator"},
        "javascript": {"unary_expression", "update_expression"},
        "cpp": {"unary_expression", "update_expression", "pointer_expression"},
    },
    "conditional_expression": {
        "python": {"conditional_expression"}, "javascript": {"ternary_expression"},
        "cpp": {"conditional_expression"},
    },
    "string_literal": {
        "python": {"string"}, "javascript": {"string", "template_string"},
        "cpp": {"string_literal", "raw_string_literal", "char_literal"},
    },
    "numeric_literal": {"python": {"integer", "float"}, "javascript": {"number"},
                        "cpp": {"number_literal"}},
    "boolean_literal": {l: {"true", "false"} for l in ("python", "javascript", "cpp")},
    "null_literal": {"python": {"none"}, "javascript": {"null"}, "cpp": {"null"}},
    "array_literal": {"python": {"list"}, "javascript": {"array"}},
    "object_literal": {"python": {"dictionary"}, "javascript": {"object"}},
    "decorator": {"python": {"decorator"}, "javascript": {"decorator"}},
    "attribute": {"cpp": {"attribute_declaration"}},
    "access_modifier": {"cpp": {"access_specifier"}},
    "identifier": {
        "python": {"identifier"},
        "javascript": {"identifier", "property_identifier", "shorthand_property_identifier",
                       "shorthand_property_identifier_pattern", "private_property_identifier"},
        "cpp": {"identifier", "field_identifier", "type_identifier", "namespace_identifier"},
    },
    "comment": {l: {"comment"} for l in ("python", "javascript", "cpp")},
}

_EXPR = {
    "python": {
        "await", "binary_operator", "boolean_operator", "call", "comparison_operator",
        "conditional_expression", "lambda", "named_expression", "not_operator",
        "unary_operator", "attribute", "subscript", "parenthesized_expression",
        "list_comprehension", "dictionary_comprehension", "set_comprehension",
        "generator_expression", "string", "concatenated_string", "integer", "float",
        "true", "false", "none", "list", "dictionary", "set", "tuple", "ellipsis",
    },
    "javascript": {
        "assignment_expression", "augmented_assignment_expression", "await_expression",
        "binary_expression", "call_expression", "member_expression", "subscript_expression",
        "new_expression", "parenthesized_expression", "sequence_expression",
        "ternary_expression", "unary_expression", "update_expression", "yield_expression",
        "arrow_function", "function_expression", "generator_function", "class",
        "string", "template_string", "number", "regex", "true", "false", "null",
        "undefined", "array", "object", "this", "super",
    },
    "cpp": {
        "assignment_expression", "binary_expression", "call_expression", "cast_expression",
        "comma_expression", "conditional_expression", "field_expression",
        "subscript_expression", "unary_expression", "update_expression",
        "pointer_expression", "parenthesized_expression", "sizeof_expression",
        "alignof_expression", "new_expression", "delete_expression", "lambda_expression",
        "co_await_expression", "fold_expression", "compound_literal_expression",
        "string_literal", "raw_string_literal", "concatenated_string", "char_literal",
        "number_literal", "true", "false", "null", "this", "user_defined_literal",
        "initializer_list",
    },
}

_LITERAL_PARTS = ("string_literal", "numeric_literal", "boolean_literal", "null_literal",
                  "array_literal", "object_literal")
_LITERAL_EXTRA = {"python": {"concatenated_string"}, "javascript": {"regex"},
                  "cpp": {"concatenated_string", "user_defined_literal"}}


def _simple(sel, lang):
    return _S.get(sel, {}).get(lang, set())


def _parent_types(stack):
    return [n.type for n, _ in stack]


def _is_py_method(node):
    p = node.parent
    if p is not None and p.type == "decorated_definition":
        p = p.parent
    if p is None or p.type != "block":
        return False
    gp = p.parent
    return gp is not None and gp.type == "class_definition"


def _cpp_decl_is_function(node):
    d = node.child_by_field_name("declarator")
    while d is not None and d.type in ("pointer_declarator", "reference_declarator",
                                       "attributed_declarator", "parenthesized_declarator"):
        nd = d.child_by_field_name("declarator")
        if nd is None:
            break
        d = nd
    return d is not None and d.type == "function_declarator"


def _cpp_is_const(node):
    for c in node.children:
        if c.type == "type_qualifier" and c.text.strip() in (b"const", b"constexpr", b"constinit"):
            return True
        if c.type in ("const", "constexpr"):
            return True
    return False


def _matches(sel, lang, node, field):
    if lang in _NEW:
        return _matches_new(sel, lang, node, field)
    t = node.type
    named = node.is_named
    if sel == "operator":
        return field in ("operator", "operators")
    if not named:
        return False
    if sel == "expression":
        return t in _EXPR[lang]
    if sel == "literal":
        if t in _LITERAL_EXTRA[lang]:
            return True
        return any(t in _simple(p, lang) for p in _LITERAL_PARTS)
    if sel == "statement":
        if lang == "cpp" and t in ("for_range_loop", "declaration") and sel == "statement":
            return t == "for_range_loop" or (node.parent is not None and node.parent.type == "compound_statement")
        if lang == "javascript" and t in ("lexical_declaration", "variable_declaration"):
            return True
        return t.endswith("_statement") and not t.startswith("type_alias") and t not in (
            "compound_statement", "statement_block", "case_statement")
    if sel == "parameter":
        p = node.parent
        return p is not None and t != "comment" and p.type in (
            "parameters", "lambda_parameters", "formal_parameters", "parameter_list")
    if sel == "argument":
        p = node.parent
        return p is not None and t != "comment" and p.type in ("argument_list", "arguments")
    if sel == "variable_declaration":
        return _is_var_decl(lang, node)
    if sel == "constant_declaration":
        if lang == "javascript":
            return t == "lexical_declaration" and node.child(0) is not None and node.child(0).type == "const"
        if lang == "cpp":
            return t == "declaration" and not _cpp_decl_is_function(node) and _cpp_is_const(node)
        return False
    if sel == "method_declaration":
        if lang == "python":
            return t == "function_definition" and _is_py_method(node)
        if lang == "javascript":
            return t == "method_definition"
        if lang == "cpp":
            p = node.parent
            if p is not None and p.type == "template_declaration":
                p = p.parent
            if t == "function_definition":
                return p is not None and p.type == "field_declaration_list"
            if t == "field_declaration":
                return _cpp_decl_is_function(node)
            return False
    if sel == "function_declaration" and lang == "cpp":
        return t == "function_definition" or (t == "declaration" and _cpp_decl_is_function(node))
    if sel == "type":
        if lang == "python":
            return t == "type"
        if lang == "cpp":
            return field == "type" or t == "type_descriptor"
        return False
    if sel == "annotation":
        if lang == "python":
            return t == "type"
        return False
    if sel == "definition":
        if lang == "python":
            return t in ("function_definition", "class_definition", "decorated_definition")
        if lang == "javascript":
            return t in ("function_declaration", "generator_function_declaration",
                         "class_declaration", "method_definition", "field_definition")
        return t in ("function_definition", "namespace_definition", "concept_definition") or (
            t in ("class_specifier", "struct_specifier", "union_specifier", "enum_specifier")
            and node.child_by_field_name("body") is not None)
    if sel == "declaration":
        for sub in ("variable_declaration", "constant_declaration", "type_declaration",
                    "function_declaration", "class_declaration", "struct_declaration",
                    "enum_declaration", "field_declaration", "namespace"):
            if _matches(sub, lang, node, field):
                return True
        if lang == "cpp" and t in ("declaration", "template_declaration"):
            return True
        return False
    return t in _simple(sel, lang)


def _is_var_decl(lang, node):
    t = node.type
    if lang == "javascript":
        return t in ("lexical_declaration", "variable_declaration")
    if lang == "cpp":
        return t == "declaration" and not _cpp_decl_is_function(node)
    if lang == "python":
        return t == "assignment" and node.parent is not None and node.parent.type == "expression_statement"
    return False


def find_selector_matches(selector, lang, src_bytes, tree=None):
    """Return list of (start_byte, end_byte) in pre-order traversal order."""
    if tree is None:
        tree = get_parser(lang).parse(src_bytes)
    out = []
    cursor = tree.walk()
    # Iterative pre-order traversal tracking field names.
    while True:
        node = cursor.node
        if node.end_byte > node.start_byte and _matches(selector, lang, node, cursor.field_name):
            end = node.end_byte
            if node.type.startswith("preproc_"):
                while end > node.start_byte and src_bytes[end - 1:end] in (b"\n", b"\r", b" ", b"\t"):
                    end -= 1
            out.append((node.start_byte, end))
        if cursor.goto_first_child():
            continue
        while not cursor.goto_next_sibling():
            if not cursor.goto_parent():
                return out


# ---------------------------------------------------------------------------
# Rust / Java / Go / Haskell
# ---------------------------------------------------------------------------

_NEW = {
    "rust": {
        "program": {"source_file"}, "module": {"source_file", "mod_item"},
        "namespace": {"mod_item"},
        "import": {"use_declaration", "extern_crate_declaration"},
        "export": set(),
        "variable_declaration": {"let_declaration", "static_item"},
        "constant_declaration": {"const_item"},
        "type_declaration": {"type_item", "associated_type"},
        "function_declaration": {"function_item", "function_signature_item"},
        "class_declaration": {"impl_item"},
        "interface_declaration": {"trait_item"},
        "struct_declaration": {"struct_item", "union_item"},
        "enum_declaration": {"enum_item"},
        "field_declaration": {"field_declaration"},
        "generic_type": {"generic_type", "generic_type_with_turbofish"},
        "block": {"block", "unsafe_block", "async_block", "const_block", "try_block", "gen_block"},
        "return_statement": {"return_expression"},
        "throw_statement": set(),
        "break_statement": {"break_expression"},
        "continue_statement": {"continue_expression"},
        "if_statement": {"if_expression"},
        "else_clause": {"else_clause"},
        "switch_statement": {"match_expression"},
        "case_clause": {"match_arm"},
        "for_statement": {"for_expression"},
        "while_statement": {"while_expression", "loop_expression"},
        "assignment_expression": {"assignment_expression", "compound_assignment_expr"},
        "call_expression": {"call_expression", "macro_invocation"},
        "member_expression": {"field_expression"},
        "subscript_expression": {"index_expression"},
        "binary_expression": {"binary_expression"},
        "unary_expression": {"unary_expression", "reference_expression"},
        "string_literal": {"string_literal", "raw_string_literal", "char_literal"},
        "numeric_literal": {"integer_literal", "float_literal"},
        "boolean_literal": {"boolean_literal"},
        "array_literal": {"array_expression"},
        "object_literal": {"struct_expression"},
        "attribute": {"attribute_item", "inner_attribute_item"},
        "annotation": {"attribute_item", "inner_attribute_item"},
        "access_modifier": {"visibility_modifier"},
        "identifier": {"identifier", "field_identifier", "type_identifier",
                       "shorthand_field_identifier"},
        "comment": {"line_comment", "block_comment"},
    },
    "java": {
        "program": {"program"}, "module": {"program", "module_declaration"},
        "namespace": {"package_declaration"},
        "import": {"import_declaration"},
        "variable_declaration": {"local_variable_declaration"},
        "constant_declaration": {"constant_declaration"},
        "type_declaration": set(),
        "function_declaration": {"method_declaration", "constructor_declaration"},
        "method_declaration": {"method_declaration", "constructor_declaration",
                               "compact_constructor_declaration"},
        "class_declaration": {"class_declaration", "record_declaration"},
        "interface_declaration": {"interface_declaration", "annotation_type_declaration"},
        "struct_declaration": {"record_declaration"},
        "enum_declaration": {"enum_declaration"},
        "field_declaration": {"field_declaration"},
        "generic_type": {"generic_type"},
        "block": {"block", "constructor_body"},
        "return_statement": {"return_statement"},
        "throw_statement": {"throw_statement"},
        "break_statement": {"break_statement"},
        "continue_statement": {"continue_statement"},
        "if_statement": {"if_statement"},
        "else_clause": set(),
        "switch_statement": {"switch_expression"},
        "case_clause": {"switch_block_statement_group", "switch_rule"},
        "for_statement": {"for_statement", "enhanced_for_statement"},
        "while_statement": {"while_statement"},
        "do_while_statement": {"do_statement"},
        "try_statement": {"try_statement", "try_with_resources_statement"},
        "catch_clause": {"catch_clause"},
        "finally_clause": {"finally_clause"},
        "assignment_expression": {"assignment_expression"},
        "call_expression": {"method_invocation", "object_creation_expression",
                            "explicit_constructor_invocation"},
        "member_expression": {"field_access"},
        "subscript_expression": {"array_access"},
        "binary_expression": {"binary_expression", "instanceof_expression"},
        "unary_expression": {"unary_expression", "update_expression"},
        "conditional_expression": {"ternary_expression"},
        "string_literal": {"string_literal", "character_literal"},
        "numeric_literal": {"decimal_integer_literal", "hex_integer_literal",
                            "octal_integer_literal", "binary_integer_literal",
                            "decimal_floating_point_literal", "hex_floating_point_literal"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"null_literal"},
        "array_literal": {"array_initializer"},
        "annotation": {"annotation", "marker_annotation"},
        "decorator": {"annotation", "marker_annotation"},
        "attribute": {"annotation", "marker_annotation"},
        "identifier": {"identifier", "type_identifier"},
        "comment": {"line_comment", "block_comment"},
    },
    "go": {
        "program": {"source_file"}, "module": {"source_file"},
        "namespace": {"package_clause"},
        "import": {"import_declaration"},
        "variable_declaration": {"var_declaration", "short_var_declaration"},
        "constant_declaration": {"const_declaration"},
        "type_declaration": {"type_declaration"},
        "function_declaration": {"function_declaration"},
        "method_declaration": {"method_declaration", "method_elem"},
        "interface_declaration": set(),
        "struct_declaration": set(),
        "field_declaration": {"field_declaration"},
        "generic_type": {"generic_type"},
        "block": {"block"},
        "return_statement": {"return_statement"},
        "break_statement": {"break_statement"},
        "continue_statement": {"continue_statement"},
        "if_statement": {"if_statement"},
        "switch_statement": {"expression_switch_statement", "type_switch_statement",
                             "select_statement"},
        "case_clause": {"expression_case", "type_case", "default_case", "communication_case"},
        "for_statement": {"for_statement"},
        "while_statement": set(),
        "assignment_expression": {"assignment_statement", "short_var_declaration"},
        "call_expression": {"call_expression"},
        "member_expression": {"selector_expression"},
        "subscript_expression": {"index_expression", "slice_expression"},
        "binary_expression": {"binary_expression"},
        "unary_expression": {"unary_expression"},
        "string_literal": {"interpreted_string_literal", "raw_string_literal", "rune_literal"},
        "numeric_literal": {"int_literal", "float_literal", "imaginary_literal"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"nil"},
        "array_literal": set(),
        "object_literal": {"composite_literal"},
        "identifier": {"identifier", "field_identifier", "type_identifier",
                       "package_identifier", "label_name"},
        "comment": {"comment"},
    },
    "haskell": {
        "program": {"haskell"}, "module": {"haskell"},
        "namespace": {"header"},
        "import": {"import"},
        "export": {"exports"},
        "variable_declaration": {"bind"},
        "type_declaration": {"type_synomym", "type_family", "type_instance", "data_family",
                             "newtype"},
        "function_declaration": {"function"},
        "class_declaration": {"class"},
        "interface_declaration": {"class"},
        "struct_declaration": {"data_type", "newtype"},
        "enum_declaration": {"data_type"},
        "field_declaration": {"field"},
        "generic_type": {"apply"},
        "block": {"do"},
        "if_statement": {"conditional"},
        "switch_statement": {"case", "lambda_case", "multi_way_if"},
        "case_clause": {"alternative"},
        "call_expression": {"apply"},
        "member_expression": {"projection"},
        "binary_expression": {"infix"},
        "unary_expression": {"negation"},
        "conditional_expression": {"conditional"},
        "string_literal": {"string", "char"},
        "numeric_literal": {"integer", "float"},
        "array_literal": {"list"},
        "object_literal": {"record"},
        "annotation": {"signature", "pragma"},
        "attribute": {"pragma"},
        "identifier": {"variable", "name", "constructor", "field_name", "module_id"},
        "comment": {"comment", "haddock"},
    },
}

_NEW_EXPR = {
    "rust": {
        "array_expression", "assignment_expression", "async_block", "await_expression",
        "binary_expression", "block", "break_expression", "call_expression",
        "closure_expression", "compound_assignment_expr", "continue_expression",
        "field_expression", "for_expression", "generic_function", "if_expression",
        "index_expression", "loop_expression", "macro_invocation", "match_expression",
        "parenthesized_expression", "range_expression", "reference_expression",
        "return_expression", "struct_expression", "try_expression", "tuple_expression",
        "type_cast_expression", "unary_expression", "unit_expression", "unsafe_block",
        "while_expression", "yield_expression", "string_literal", "raw_string_literal",
        "char_literal", "integer_literal", "float_literal", "boolean_literal",
    },
    "java": {
        "array_access", "array_creation_expression", "assignment_expression",
        "binary_expression", "cast_expression", "class_literal", "field_access",
        "instanceof_expression", "lambda_expression", "method_invocation",
        "method_reference", "object_creation_expression", "parenthesized_expression",
        "switch_expression", "ternary_expression", "unary_expression", "update_expression",
        "template_expression", "string_literal", "character_literal",
        "decimal_integer_literal", "hex_integer_literal", "octal_integer_literal",
        "binary_integer_literal", "decimal_floating_point_literal",
        "hex_floating_point_literal", "true", "false", "null_literal", "this",
        "array_initializer",
    },
    "go": {
        "binary_expression", "call_expression", "composite_literal", "func_literal",
        "index_expression", "parenthesized_expression", "selector_expression",
        "slice_expression", "type_assertion_expression", "type_conversion_expression",
        "type_instantiation_expression", "unary_expression", "interpreted_string_literal",
        "raw_string_literal", "rune_literal", "int_literal", "float_literal",
        "imaginary_literal", "true", "false", "nil", "iota",
    },
    "haskell": {
        "apply", "infix", "negation", "lambda", "lambda_case", "lambda_cases", "let_in",
        "conditional", "multi_way_if", "case", "do", "parens", "tuple", "list",
        "list_comprehension", "arithmetic_sequence", "left_section", "right_section",
        "record", "projection", "projection_selector", "type_application", "literal",
        "string", "char", "integer", "float", "unit", "empty_list", "quasiquote",
        "splice",
    },
}

_NEW_STATEMENT = {
    "rust": {"expression_statement", "let_declaration", "empty_statement"},
    "java": None,  # *_statement + local_variable_declaration
    "go": None,    # *_statement + declarations inside blocks
    "haskell": set(),
}

_NEW_PARAM_PARENTS = {
    "rust": {"parameters", "closure_parameters"},
    "java": {"formal_parameters", "inferred_parameters"},
    "go": {"parameter_list"},
    "haskell": {"patterns"},
}

_NEW_ARG_PARENTS = {
    "rust": {"arguments"},
    "java": {"argument_list"},
    "go": {"argument_list"},
    "haskell": set(),
}

_NEW_OPERATOR_TYPES = {
    "haskell": {"operator", "constructor_operator"},
}

_NEW_TYPE_TYPES = {
    "rust": {"primitive_type", "type_identifier", "generic_type", "reference_type",
             "pointer_type", "array_type", "tuple_type", "function_type", "scoped_type_identifier",
             "unit_type", "never_type", "dynamic_type", "abstract_type", "bounded_type"},
    "java": {"integral_type", "floating_point_type", "boolean_type", "void_type",
             "type_identifier", "generic_type", "array_type", "scoped_type_identifier",
             "annotated_type"},
    "go": {"type_identifier", "qualified_type", "generic_type", "pointer_type", "array_type",
           "implicit_length_array_type", "slice_type", "map_type", "channel_type",
           "function_type", "struct_type", "interface_type", "parenthesized_type",
           "negated_type"},
    "haskell": set(),
}

_NEW_LITERAL_EXTRA = {
    "rust": {"negative_literal"},
    "java": {"string_literal"},
    "go": {"composite_literal", "func_literal"},
    "haskell": {"literal", "unit", "empty_list", "tuple"},
}


def _go_type_spec_kind(node, kind):
    for c in node.children:
        if c.type == "type_spec":
            t = c.child_by_field_name("type")
            if t is not None and t.type == kind:
                return True
    return False


def _rust_in_impl_or_trait(node):
    p = node.parent
    if p is None or p.type != "declaration_list":
        return False
    gp = p.parent
    return gp is not None and gp.type in ("impl_item", "trait_item")


def _matches_new(sel, lang, node, field):
    t = node.type
    if sel == "operator":
        if field in ("operator", "operators"):
            return True
        return node.is_named and t in _NEW_OPERATOR_TYPES.get(lang, ())
    if not node.is_named:
        return False
    table = _NEW[lang]
    if sel == "expression":
        return t in _NEW_EXPR[lang]
    if sel == "literal":
        if t in _NEW_LITERAL_EXTRA[lang]:
            return True
        return any(t in table.get(p, ()) for p in _LITERAL_PARTS)
    if sel == "statement":
        stm = _NEW_STATEMENT[lang]
        if stm is not None:
            return t in stm
        if t.endswith("_statement"):
            return True
        if lang == "java":
            return t == "local_variable_declaration" or (
                t in ("class_declaration", "record_declaration")
                and node.parent is not None and node.parent.type == "block")
        if lang == "go":
            return t in ("var_declaration", "const_declaration", "type_declaration",
                         "short_var_declaration") and node.parent is not None and (
                node.parent.type in ("block", "statement_list"))
        return False
    if sel == "parameter":
        p = node.parent
        if p is None or t in ("line_comment", "block_comment", "comment"):
            return False
        return p.type in _NEW_PARAM_PARENTS[lang]
    if sel == "argument":
        p = node.parent
        if p is None or t in ("line_comment", "block_comment", "comment"):
            return False
        if lang == "haskell":
            return field == "argument" and p.type == "apply"
        return p.type in _NEW_ARG_PARENTS[lang]
    if sel == "type":
        if lang == "haskell":
            return field == "type" or (node.parent is not None and node.parent.type == "signature"
                                       and field == "type")
        if field in ("type", "return_type", "value") and node.parent is not None and \
                node.parent.type in ("type_arguments",):
            return True
        return field in ("type", "return_type", "element", "key") and t in _NEW_TYPE_TYPES[lang]
    if sel == "method_declaration":
        if lang == "rust":
            return t in ("function_item", "function_signature_item") and _rust_in_impl_or_trait(node)
        return t in table.get(sel, ())
    if lang == "haskell" and t == "function" and sel in (
            "function_declaration", "definition", "declaration"):
        return node.child_by_field_name("name") is not None or \
            node.child_by_field_name("match") is not None
    if sel == "interface_declaration" and lang == "go":
        return t == "type_declaration" and _go_type_spec_kind(node, "interface_type")
    if sel == "struct_declaration" and lang == "go":
        return t == "type_declaration" and _go_type_spec_kind(node, "struct_type")
    if sel == "definition":
        defs = {
            "rust": {"function_item", "struct_item", "enum_item", "union_item", "trait_item",
                     "impl_item", "mod_item", "macro_definition", "type_item", "const_item",
                     "static_item"},
            "java": {"class_declaration", "interface_declaration", "enum_declaration",
                     "record_declaration", "annotation_type_declaration",
                     "method_declaration", "constructor_declaration"},
            "go": {"function_declaration", "method_declaration", "type_declaration"},
            "haskell": {"function", "bind", "data_type", "newtype", "class", "instance",
                        "type_synomym"},
        }[lang]
        if lang == "rust" and t == "mod_item":
            return node.child_by_field_name("body") is not None
        return t in defs
    if sel == "declaration":
        for sub in ("variable_declaration", "constant_declaration", "type_declaration",
                    "function_declaration", "method_declaration", "class_declaration",
                    "interface_declaration", "struct_declaration", "enum_declaration",
                    "field_declaration", "namespace"):
            if _matches_new(sub, lang, node, field):
                return True
        if lang == "haskell":
            return t in ("signature", "instance", "data_type", "newtype", "class",
                         "type_synomym", "fixity", "pattern_synonym")
        if lang == "rust":
            return t in ("trait_item", "macro_definition", "foreign_mod_item")
        return False
    return t in table.get(sel, ())
