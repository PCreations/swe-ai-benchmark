"""Generic node-type selectors mapped onto tree-sitter grammars."""

SELECTORS = [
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
SELECTOR_SET = set(SELECTORS)

# Simple type-name mappings: selector -> {lang: set(node types)}
_T = {
    "python": {
        "program": {"module"},
        "module": {"module"},
        "import": {"import_statement", "import_from_statement", "future_import_statement"},
        "class_declaration": {"class_definition"},
        "generic_type": {"generic_type"},
        "block": {"block"},
        "return_statement": {"return_statement"},
        "throw_statement": {"raise_statement"},
        "break_statement": {"break_statement"},
        "continue_statement": {"continue_statement"},
        "if_statement": {"if_statement"},
        "else_clause": {"else_clause"},
        "switch_statement": {"match_statement"},
        "case_clause": {"case_clause"},
        "for_statement": {"for_statement"},
        "while_statement": {"while_statement"},
        "try_statement": {"try_statement"},
        "catch_clause": {"except_clause", "except_group_clause"},
        "finally_clause": {"finally_clause"},
        "assignment_expression": {"assignment", "augmented_assignment", "named_expression"},
        "call_expression": {"call"},
        "member_expression": {"attribute"},
        "subscript_expression": {"subscript"},
        "binary_expression": {"binary_operator", "boolean_operator", "comparison_operator"},
        "unary_expression": {"unary_operator", "not_operator"},
        "conditional_expression": {"conditional_expression"},
        "string_literal": {"string", "concatenated_string"},
        "numeric_literal": {"integer", "float"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"none"},
        "array_literal": {"list"},
        "object_literal": {"dictionary"},
        "annotation": {"type"},
        "decorator": {"decorator"},
        "identifier": {"identifier"},
        "comment": {"comment"},
        "type": {"type"},
    },
    "javascript": {
        "program": {"program"},
        "module": {"program"},
        "import": {"import_statement"},
        "export": {"export_statement"},
        "declaration": {"function_declaration", "generator_function_declaration",
                        "class_declaration", "lexical_declaration", "variable_declaration"},
        "definition": {"function_declaration", "generator_function_declaration",
                       "class_declaration", "method_definition", "field_definition"},
        "variable_declaration": {"lexical_declaration", "variable_declaration"},
        "type_declaration": {"class_declaration"},
        "function_declaration": {"function_declaration", "generator_function_declaration"},
        "method_declaration": {"method_definition"},
        "class_declaration": {"class_declaration"},
        "field_declaration": {"field_definition"},
        "block": {"statement_block"},
        "return_statement": {"return_statement"},
        "throw_statement": {"throw_statement"},
        "break_statement": {"break_statement"},
        "continue_statement": {"continue_statement"},
        "if_statement": {"if_statement"},
        "else_clause": {"else_clause"},
        "switch_statement": {"switch_statement"},
        "case_clause": {"switch_case", "switch_default"},
        "for_statement": {"for_statement", "for_in_statement"},
        "while_statement": {"while_statement"},
        "do_while_statement": {"do_statement"},
        "try_statement": {"try_statement"},
        "catch_clause": {"catch_clause"},
        "finally_clause": {"finally_clause"},
        "assignment_expression": {"assignment_expression", "augmented_assignment_expression"},
        "call_expression": {"call_expression"},
        "member_expression": {"member_expression"},
        "subscript_expression": {"subscript_expression"},
        "binary_expression": {"binary_expression"},
        "unary_expression": {"unary_expression", "update_expression"},
        "conditional_expression": {"ternary_expression"},
        "string_literal": {"string", "template_string"},
        "numeric_literal": {"number"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"null"},
        "array_literal": {"array"},
        "object_literal": {"object"},
        "decorator": {"decorator"},
        "identifier": {"identifier", "property_identifier", "shorthand_property_identifier",
                       "private_property_identifier", "shorthand_property_identifier_pattern"},
        "comment": {"comment", "html_comment"},
    },
    "cpp": {
        "program": {"translation_unit"},
        "module": {"translation_unit"},
        "namespace": {"namespace_definition"},
        "import": {"preproc_include"},
        "generic_type": {"template_type"},
        "block": {"compound_statement"},
        "return_statement": {"return_statement"},
        "throw_statement": {"throw_statement"},
        "break_statement": {"break_statement"},
        "continue_statement": {"continue_statement"},
        "if_statement": {"if_statement"},
        "else_clause": {"else_clause"},
        "switch_statement": {"switch_statement"},
        "case_clause": {"case_statement"},
        "for_statement": {"for_statement", "for_range_loop"},
        "while_statement": {"while_statement"},
        "do_while_statement": {"do_statement"},
        "try_statement": {"try_statement"},
        "catch_clause": {"catch_clause"},
        "finally_clause": set(),
        "assignment_expression": {"assignment_expression"},
        "call_expression": {"call_expression"},
        "member_expression": {"field_expression"},
        "subscript_expression": {"subscript_expression"},
        "binary_expression": {"binary_expression"},
        "unary_expression": {"unary_expression", "update_expression", "pointer_expression"},
        "conditional_expression": {"conditional_expression"},
        "string_literal": {"string_literal", "raw_string_literal", "concatenated_string",
                           "char_literal"},
        "numeric_literal": {"number_literal"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"null"},
        "array_literal": {"initializer_list"},
        "object_literal": set(),
        "attribute": {"attribute"},
        "access_modifier": {"access_specifier"},
        "identifier": {"identifier", "field_identifier", "type_identifier",
                       "namespace_identifier"},
        "comment": {"comment"},
        "struct_declaration": {"struct_specifier"},
        "enum_declaration": {"enum_specifier"},
    },
}

_T["rust"] = {
    "program": {"source_file"},
    "module": {"source_file"},
    "namespace": {"mod_item"},
    "import": {"use_declaration", "extern_crate_declaration"},
    "declaration": {"function_item", "function_signature_item", "struct_item", "enum_item",
                    "union_item", "trait_item", "impl_item", "type_item", "const_item",
                    "static_item", "let_declaration", "mod_item", "macro_definition"},
    "definition": {"function_item", "struct_item", "enum_item", "union_item", "trait_item",
                   "impl_item", "mod_item", "macro_definition", "const_item", "static_item",
                   "type_item"},
    "variable_declaration": {"let_declaration", "static_item"},
    "constant_declaration": {"const_item"},
    "type_declaration": {"struct_item", "enum_item", "union_item", "trait_item", "type_item"},
    "interface_declaration": {"trait_item"},
    "struct_declaration": {"struct_item"},
    "enum_declaration": {"enum_item"},
    "field_declaration": {"field_declaration"},
    "generic_type": {"generic_type"},
    "block": {"block"},
    "return_statement": {"return_expression"},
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
    "access_modifier": {"visibility_modifier"},
    "identifier": {"identifier", "field_identifier", "type_identifier",
                   "shorthand_field_identifier"},
    "comment": {"line_comment", "block_comment"},
}
_T["java"] = {
    "program": {"program"},
    "module": {"program"},
    "namespace": {"package_declaration"},
    "import": {"import_declaration"},
    "declaration": {"class_declaration", "interface_declaration", "enum_declaration",
                    "record_declaration", "annotation_type_declaration", "method_declaration",
                    "constructor_declaration", "field_declaration",
                    "local_variable_declaration", "constant_declaration"},
    "definition": {"class_declaration", "interface_declaration", "enum_declaration",
                   "record_declaration", "annotation_type_declaration", "method_declaration",
                   "constructor_declaration"},
    "variable_declaration": {"local_variable_declaration"},
    "type_declaration": {"class_declaration", "interface_declaration", "enum_declaration",
                         "record_declaration", "annotation_type_declaration"},
    "method_declaration": {"method_declaration", "constructor_declaration"},
    "class_declaration": {"class_declaration", "record_declaration"},
    "interface_declaration": {"interface_declaration", "annotation_type_declaration"},
    "enum_declaration": {"enum_declaration"},
    "field_declaration": {"field_declaration", "constant_declaration"},
    "generic_type": {"generic_type"},
    "block": {"block"},
    "return_statement": {"return_statement"},
    "throw_statement": {"throw_statement"},
    "break_statement": {"break_statement"},
    "continue_statement": {"continue_statement"},
    "if_statement": {"if_statement"},
    "switch_statement": {"switch_expression"},
    "case_clause": {"switch_block_statement_group", "switch_rule"},
    "for_statement": {"for_statement", "enhanced_for_statement"},
    "while_statement": {"while_statement"},
    "do_while_statement": {"do_statement"},
    "try_statement": {"try_statement", "try_with_resources_statement"},
    "catch_clause": {"catch_clause"},
    "finally_clause": {"finally_clause"},
    "assignment_expression": {"assignment_expression"},
    "call_expression": {"method_invocation"},
    "member_expression": {"field_access"},
    "subscript_expression": {"array_access"},
    "binary_expression": {"binary_expression"},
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
    "identifier": {"identifier", "type_identifier"},
    "comment": {"line_comment", "block_comment"},
}
_T["go"] = {
    "program": {"source_file"},
    "module": {"source_file"},
    "namespace": {"package_clause"},
    "import": {"import_declaration"},
    "declaration": {"function_declaration", "method_declaration", "type_declaration",
                    "var_declaration", "const_declaration", "short_var_declaration"},
    "definition": {"function_declaration", "method_declaration", "type_declaration"},
    "variable_declaration": {"var_declaration", "short_var_declaration"},
    "constant_declaration": {"const_declaration"},
    "type_declaration": {"type_declaration"},
    "function_declaration": {"function_declaration"},
    "method_declaration": {"method_declaration", "method_elem"},
    "field_declaration": {"field_declaration"},
    "generic_type": {"generic_type"},
    "block": {"block"},
    "return_statement": {"return_statement"},
    "break_statement": {"break_statement"},
    "continue_statement": {"continue_statement"},
    "if_statement": {"if_statement"},
    "switch_statement": {"expression_switch_statement", "type_switch_statement",
                         "select_statement"},
    "case_clause": {"expression_case", "default_case", "type_case", "communication_case"},
    "for_statement": {"for_statement"},
    "assignment_expression": {"assignment_statement"},
    "call_expression": {"call_expression"},
    "member_expression": {"selector_expression"},
    "subscript_expression": {"index_expression", "slice_expression"},
    "binary_expression": {"binary_expression"},
    "unary_expression": {"unary_expression"},
    "string_literal": {"interpreted_string_literal", "raw_string_literal", "rune_literal"},
    "numeric_literal": {"int_literal", "float_literal", "imaginary_literal"},
    "boolean_literal": {"true", "false"},
    "null_literal": {"nil"},
    "identifier": {"identifier", "field_identifier", "type_identifier", "package_identifier"},
    "comment": {"comment"},
}
_T["haskell"] = {
    "program": {"haskell"},
    "module": {"haskell"},
    "import": {"import"},
    "export": {"export", "module_export"},
    "declaration": {"signature", "bind", "function", "data_type", "newtype",
                    "type_synomym", "class", "instance", "type_family", "data_family",
                    "type_instance", "data_instance", "deriving_instance", "fixity",
                    "foreign_import", "foreign_export", "pattern_synonym"},
    "definition": {"function", "bind", "data_type", "newtype", "type_synomym", "class",
                   "instance", "type_family", "data_family"},
    "variable_declaration": {"bind"},
    "type_declaration": {"data_type", "newtype", "type_synomym", "type_family",
                         "data_family"},
    "class_declaration": {"class"},
    "field_declaration": {"field"},
    "if_statement": {"conditional"},
    "switch_statement": {"case"},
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
    "annotation": {"pragma"},
    "identifier": {"variable", "constructor", "name"},
    "comment": {"comment", "haddock"},
}

for _lang, _m in _T.items():
    _m["literal"] = set().union(*(_m.get(k, set()) for k in (
        "string_literal", "numeric_literal", "boolean_literal", "null_literal",
        "array_literal", "object_literal")))
_T["javascript"]["literal"] |= {"regex"}

_EXTRA_EXPR = {
    "python": {"lambda", "await", "parenthesized_expression", "list_comprehension",
               "dictionary_comprehension", "set_comprehension", "generator_expression",
               "set", "tuple", "yield", "list_splat", "dictionary_splat", "ellipsis"},
    "javascript": {"arrow_function", "function_expression", "generator_function", "class",
                   "await_expression", "new_expression", "parenthesized_expression",
                   "sequence_expression", "yield_expression", "this", "super",
                   "spread_element", "undefined", "meta_property"},
    "cpp": {"lambda_expression", "new_expression", "delete_expression", "cast_expression",
            "sizeof_expression", "alignof_expression", "parenthesized_expression",
            "comma_expression", "this", "co_await_expression", "fold_expression",
            "compound_literal_expression", "user_defined_literal", "requires_expression"},
    "rust": {"closure_expression", "await_expression", "parenthesized_expression",
             "tuple_expression", "range_expression", "type_cast_expression", "try_expression",
             "unit_expression", "if_expression", "match_expression", "async_block",
             "self"},
    "java": {"lambda_expression", "object_creation_expression", "array_creation_expression",
             "cast_expression", "parenthesized_expression", "this", "super",
             "method_reference", "class_literal", "switch_expression",
             "instanceof_expression"},
    "go": {"func_literal", "parenthesized_expression", "type_assertion_expression",
           "type_conversion_expression", "composite_literal", "iota",
           "type_instantiation_expression"},
    "haskell": {"lambda", "let_in", "do", "parens", "tuple", "left_section", "right_section",
                "list_comprehension", "arithmetic_sequence", "lambda_case", "multi_way_if",
                "literal", "variable", "constructor", "unit", "type_application"},
}
for _lang, _m in _T.items():
    _m["expression"] = set().union(*(_m.get(k, set()) for k in (
        "assignment_expression", "call_expression", "member_expression",
        "subscript_expression", "binary_expression", "unary_expression",
        "conditional_expression", "literal"))) | _EXTRA_EXPR[_lang]

_PARAM_LISTS = {"parameters", "lambda_parameters", "formal_parameters", "parameter_list",
                "template_parameter_list", "closure_parameters", "inferred_parameters",
                "patterns"}
_ARG_LISTS = {"argument_list", "arguments"}
_NOT_PARAM = {"positional_separator", "keyword_separator", "comment"}
_OP_PARENTS = {
    "binary_operator", "boolean_operator", "comparison_operator", "unary_operator",
    "not_operator", "augmented_assignment", "assignment", "named_expression",
    "binary_expression", "unary_expression", "update_expression", "assignment_expression",
    "augmented_assignment_expression", "pointer_expression",
    "compound_assignment_expr", "reference_expression", "assignment_statement",
    "inc_statement", "dec_statement", "short_var_declaration", "instanceof_expression",
}
_NOT_OP = {"(", ")", "[", "]", "{", "}", ",", ";", ":"}
_TYPE_NODES = {
    "rust": {"primitive_type", "type_identifier", "generic_type", "reference_type",
             "pointer_type", "array_type", "tuple_type", "function_type", "scoped_type_identifier",
             "unit_type", "dynamic_type", "abstract_type", "never_type", "bounded_type"},
    "java": {"integral_type", "floating_point_type", "boolean_type", "void_type",
             "type_identifier", "generic_type", "array_type", "scoped_type_identifier",
             "annotated_type"},
    "go": {"type_identifier", "qualified_type", "pointer_type", "slice_type", "array_type",
           "map_type", "channel_type", "function_type", "struct_type", "interface_type",
           "generic_type", "parenthesized_type", "negated_type",
           "implicit_length_array_type"},
}
_TYPE_PARENT_SKIP = {
    # nodes whose children that are types should not be reported separately
    "rust": {"generic_type", "reference_type", "pointer_type", "array_type", "tuple_type",
             "scoped_type_identifier", "type_arguments", "function_type", "bounded_type",
             "dynamic_type", "abstract_type"},
    "java": {"generic_type", "array_type", "scoped_type_identifier", "type_arguments",
             "annotated_type"},
    "go": {"qualified_type", "pointer_type", "slice_type", "array_type", "map_type",
           "channel_type", "generic_type", "parenthesized_type", "type_arguments",
           "negated_type", "implicit_length_array_type"},
}


def _is_type_node(lang, n):
    if not n.is_named or n.type in ("comment", "line_comment", "block_comment"):
        return False
    p = n.parent
    if lang == "haskell":
        return p is not None and p.child_by_field_name("type") == n
    if n.type not in _TYPE_NODES[lang]:
        return False
    if p is None:
        return True
    if p.child_by_field_name("name") == n:
        return False
    return p.type not in _TYPE_PARENT_SKIP[lang]


_HS_DECL_PARENTS = {"declarations", "class_declarations", "instance_declarations",
                    "local_binds", "binding_list", "let"}
_HS_DECL_ONLY = {"function", "bind", "signature"}


def _rust_in_impl(n):
    p = n.parent
    return p is not None and p.type == "declaration_list" and \
        _parent_type(p) in ("impl_item", "trait_item")


def _java_has_modifier(n, words):
    for c in n.children:
        if c.type == "modifiers":
            for k in c.children:
                if k.type in words:
                    return True
    return False


def _go_type_spec_kind(n):
    if n.type != "type_spec":
        return None
    t = n.child_by_field_name("type")
    return t.type if t is not None else None


def _go_composite_kind(n):
    if n.type != "composite_literal":
        return None
    t = n.child_by_field_name("type")
    if t is None:
        return None
    if t.type in ("array_type", "slice_type", "implicit_length_array_type"):
        return "array"
    return "object"


def _parent_type(n):
    p = n.parent
    return p.type if p is not None else None


def _py_in_class(n):
    """True if statement node n sits directly in a class body."""
    p = n.parent
    if p is not None and p.type == "decorated_definition":
        p = p.parent
    return p is not None and p.type == "block" and _parent_type(p) == "class_definition"


def _py_assign_stmt(n):
    return n.type == "assignment" and _parent_type(n) == "expression_statement"


def _py_assign_is_const(n):
    left = n.child_by_field_name("left")
    if left is None or left.type != "identifier":
        return False
    name = left.text.decode("utf-8", "replace")
    return any(c.isalpha() for c in name) and name.upper() == name


def _cpp_decl_is_function(n):
    d = n.child_by_field_name("declarator")
    while d is not None and d.type in ("pointer_declarator", "reference_declarator",
                                       "attributed_declarator", "parenthesized_declarator"):
        if d.type == "parenthesized_declarator":
            kids = d.named_children
            d = kids[0] if kids else None
        else:
            d = d.child_by_field_name("declarator") or (d.named_children[-1] if d.named_children else None)
    return d is not None and d.type == "function_declarator"


def _cpp_has_const(n):
    for c in n.children:
        if c.type == "type_qualifier" and c.text in (b"const", b"constexpr", b"constinit"):
            return True
    return False


def _cpp_in_class(n):
    p = n.parent
    if p is not None and p.type == "template_declaration":
        p = p.parent
    return p is not None and p.type == "field_declaration_list"


def _cpp_specifier_is_decl(n):
    if n.child_by_field_name("body") is not None:
        return True
    p = n.parent
    return p is not None and p.type in ("declaration", "field_declaration") \
        and p.child_by_field_name("declarator") is None


def _js_is_const(n):
    if n.type != "lexical_declaration":
        return False
    k = n.child_by_field_name("kind")
    return k is not None and k.text == b"const"


def _special(sel, lang, n):
    t = n.type
    if sel == "parameter":
        p = n.parent
        if p is None:
            return False
        if p.type in _PARAM_LISTS:
            return n.is_named and t not in _NOT_PARAM
        if p.type == "arrow_function" and p.child_by_field_name("parameter") == n:
            return True
        return False
    if sel == "argument":
        if lang == "haskell":
            p = n.parent
            return p is not None and p.type == "apply" and p.child_by_field_name("argument") == n
        return n.is_named and t not in ("comment", "line_comment", "block_comment") \
            and _parent_type(n) in _ARG_LISTS
    if sel == "statement":
        if lang == "haskell":
            return n.is_named and t not in ("comment", "haddock") and _parent_type(n) == "do"
        if lang == "rust" and t in ("let_declaration", "empty_statement"):
            return True
        if lang == "java" and t == "local_variable_declaration":
            return True
        if lang == "go" and t in ("short_var_declaration", "var_declaration",
                                  "const_declaration") and _parent_type(n) in (
                                      "block", "statement_list"):
            return True
        return n.is_named and (t.endswith("_statement") or t == "expression_statement")
    if sel == "operator":
        if lang == "haskell":
            return t in ("operator", "constructor_operator") and _parent_type(n) == "infix"
        return (not n.is_named and _parent_type(n) in _OP_PARENTS and t not in _NOT_OP
                and n.parent.child_by_field_name("left") != n)
    if lang == "python":
        if sel in ("declaration", "definition"):
            if t in ("function_definition", "class_definition"):
                return True
            if sel == "definition":
                return t == "decorated_definition"
            return t == "type_alias_statement" or _py_assign_stmt(n)
        if sel == "variable_declaration":
            return _py_assign_stmt(n) and not _py_in_class(n.parent)
        if sel == "constant_declaration":
            return _py_assign_stmt(n) and _py_assign_is_const(n)
        if sel == "type_declaration":
            return t in ("class_definition", "type_alias_statement")
        if sel == "function_declaration":
            return t == "function_definition" and not _py_in_class(n)
        if sel == "method_declaration":
            return t == "function_definition" and _py_in_class(n)
        if sel == "field_declaration":
            return _py_assign_stmt(n) and _py_in_class(n.parent)
        return False
    if lang == "javascript":
        if sel == "constant_declaration":
            return _js_is_const(n)
        return False
    if lang == "cpp":
        if sel == "declaration":
            return t in ("declaration", "alias_declaration", "type_definition",
                         "using_declaration", "template_declaration", "field_declaration")
        if sel == "definition":
            if t in ("function_definition", "namespace_definition"):
                return True
            if t in ("class_specifier", "struct_specifier", "union_specifier", "enum_specifier"):
                return n.child_by_field_name("body") is not None
            return False
        if sel == "variable_declaration":
            return t == "declaration" and not _cpp_decl_is_function(n)
        if sel == "constant_declaration":
            return t == "declaration" and not _cpp_decl_is_function(n) and _cpp_has_const(n)
        if sel == "type_declaration":
            if t in ("class_specifier", "struct_specifier", "union_specifier", "enum_specifier"):
                return _cpp_specifier_is_decl(n)
            return t in ("type_definition", "alias_declaration")
        if sel == "function_declaration":
            if t == "function_definition":
                return not _cpp_in_class(n)
            return t == "declaration" and _cpp_decl_is_function(n)
        if sel == "method_declaration":
            if t == "function_definition":
                return _cpp_in_class(n)
            return t == "field_declaration" and _cpp_decl_is_function(n)
        if sel == "class_declaration":
            return t == "class_specifier" and _cpp_specifier_is_decl(n)
        if sel == "struct_declaration":
            return t == "struct_specifier" and _cpp_specifier_is_decl(n)
        if sel == "enum_declaration":
            return t == "enum_specifier" and _cpp_specifier_is_decl(n)
        if sel == "field_declaration":
            return t == "field_declaration" and not _cpp_decl_is_function(n)
        if sel == "type":
            if not n.is_named or t == "comment":
                return False
            p = n.parent
            return (p is not None and p.child_by_field_name("type") == n) or t == "type_descriptor"
        return False
    if sel == "type" and lang in ("rust", "java", "go", "haskell"):
        return _is_type_node(lang, n)
    if lang == "rust":
        if sel == "function_declaration":
            return t in ("function_item", "function_signature_item") and not _rust_in_impl(n)
        if sel == "method_declaration":
            return t in ("function_item", "function_signature_item") and _rust_in_impl(n)
        return False
    if lang == "java":
        if sel == "constant_declaration":
            if t == "constant_declaration":
                return True
            return t in ("field_declaration", "local_variable_declaration") and \
                _java_has_modifier(n, {"final"})
        if sel == "access_modifier":
            return t in ("public", "private", "protected") and _parent_type(n) == "modifiers"
        return False
    if lang == "go":
        if sel == "interface_declaration":
            return _go_type_spec_kind(n) == "interface_type"
        if sel == "struct_declaration":
            return _go_type_spec_kind(n) == "struct_type"
        if sel == "array_literal":
            return _go_composite_kind(n) == "array"
        if sel == "object_literal":
            return _go_composite_kind(n) == "object"
        if sel == "literal":
            return t in _T["go"]["literal"] or _go_composite_kind(n) is not None
        return False
    if lang == "haskell":
        if sel in ("declaration", "definition", "variable_declaration"):
            if t in _HS_DECL_ONLY:
                if _parent_type(n) not in _HS_DECL_PARENTS:
                    return False
                if sel == "definition":
                    return t != "signature"
                if sel == "variable_declaration":
                    return t == "bind"
                return True
            return n.is_named and t in _T["haskell"].get(sel, set())
        if sel in ("function_declaration", "method_declaration"):
            if _parent_type(n) not in _HS_DECL_PARENTS:
                return False
            if t not in ("function", "bind"):
                return False
            p = n.parent
            in_cls = p is not None and p.type in ("class_declarations",
                                                  "instance_declarations")
            if sel == "method_declaration":
                return in_cls
            return t == "function" and not in_cls
        return False
    return False


_SPECIAL_ONLY = {
    "python": {"declaration", "definition", "variable_declaration", "constant_declaration",
               "type_declaration", "function_declaration", "method_declaration",
               "field_declaration"},
    "javascript": {"constant_declaration"},
    "cpp": {"declaration", "definition", "variable_declaration", "constant_declaration",
            "type_declaration", "function_declaration", "method_declaration",
            "class_declaration", "struct_declaration", "enum_declaration",
            "field_declaration", "type"},
    "rust": {"type", "function_declaration", "method_declaration"},
    "java": {"type", "constant_declaration", "access_modifier"},
    "go": {"type", "interface_declaration", "struct_declaration", "array_literal",
           "object_literal", "literal"},
    "haskell": {"type", "function_declaration", "method_declaration", "declaration",
                "definition", "variable_declaration"},
}
_GENERIC_SPECIAL = {"parameter", "argument", "statement", "operator"}


def select_nodes(root, lang, sel):
    """Return list of nodes in tree (pre-order) matching selector."""
    types = _T[lang].get(sel, set())
    use_special = sel in _GENERIC_SPECIAL or sel in _SPECIAL_ONLY[lang]
    if not types and not use_special:
        return []
    out = []
    stack = [root]
    while stack:
        n = stack.pop()
        if use_special:
            if _special(sel, lang, n):
                out.append(n)
        elif n.type in types and (n.is_named or n.type in ("true", "false", "null")):
            out.append(n)
        stack.extend(reversed(n.children))
    return out
