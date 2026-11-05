"""Mapping from generic selector node types to tree-sitter node types."""

SELECTOR_NAMES = [
    "program", "module", "namespace", "import", "export", "declaration",
    "definition", "variable_declaration", "constant_declaration",
    "type_declaration", "function_declaration", "method_declaration",
    "class_declaration", "interface_declaration", "struct_declaration",
    "enum_declaration", "field_declaration", "type", "generic_type",
    "parameter", "argument", "block", "statement", "return_statement",
    "throw_statement", "break_statement", "continue_statement",
    "if_statement", "else_clause", "switch_statement", "case_clause",
    "for_statement", "while_statement", "do_while_statement",
    "try_statement", "catch_clause", "finally_clause", "expression",
    "assignment_expression", "call_expression", "member_expression",
    "subscript_expression", "binary_expression", "unary_expression",
    "conditional_expression", "literal", "string_literal", "numeric_literal",
    "boolean_literal", "null_literal", "array_literal", "object_literal",
    "annotation", "decorator", "attribute", "access_modifier", "operator",
    "identifier", "comment",
]
SELECTOR_SET = set(SELECTOR_NAMES)

OPERATOR_TOKENS = {
    "+", "-", "*", "/", "%", "**", "//", "@", "<<", ">>", ">>>", "&", "|",
    "^", "~", "!", "&&", "||", "??", "==", "!=", "===", "!==", "<", ">",
    "<=", ">=", "<>", "=", "+=", "-=", "*=", "/=", "%=", "**=", "//=", "@=",
    "<<=", ">>=", ">>>=", "&=", "|=", "^=", "&&=", "||=", "??=", ":=",
    "++", "--", "<=>", "->*", ".*", "and", "or", "not", "in", "is",
    "instanceof", "typeof", "void", "delete", "not in", "is not",
}
OPERATOR_PARENTS = {
    "binary_expression", "unary_expression", "assignment_expression",
    "augmented_assignment_expression", "update_expression",
    "binary_operator", "boolean_operator", "comparison_operator",
    "unary_operator", "not_operator", "augmented_assignment", "assignment",
    "named_expression", "pointer_expression",
    "compound_assignment_expr", "assignment_statement", "inc_statement",
    "dec_statement", "instanceof_expression",
}
OPERATOR_TOKENS |= {"&^", "&^=", "<-", "+=", "-=", "*=", "/=", "%="}

_TYPES = {
    "python": {
        "program": {"module"},
        "module": {"module"},
        "import": {"import_statement", "import_from_statement",
                   "future_import_statement"},
        "declaration": {"function_definition", "class_definition"},
        "definition": {"function_definition", "class_definition"},
        "variable_declaration": {"assignment"},
        "type_declaration": {"type_alias_statement"},
        "function_declaration": {"function_definition"},
        "class_declaration": {"class_definition"},
        "type": {"type"},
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
        "assignment_expression": {"assignment", "augmented_assignment",
                                  "named_expression"},
        "call_expression": {"call"},
        "member_expression": {"attribute"},
        "subscript_expression": {"subscript"},
        "binary_expression": {"binary_operator", "boolean_operator",
                              "comparison_operator"},
        "unary_expression": {"unary_operator", "not_operator"},
        "conditional_expression": {"conditional_expression"},
        "string_literal": {"string"},
        "numeric_literal": {"integer", "float"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"none"},
        "array_literal": {"list"},
        "object_literal": {"dictionary"},
        "decorator": {"decorator"},
        "annotation": {"decorator"},
        "attribute": {"attribute"},
        "identifier": {"identifier"},
        "comment": {"comment"},
        "statement": {"expression_statement", "return_statement",
                      "raise_statement", "break_statement",
                      "continue_statement", "if_statement", "for_statement",
                      "while_statement", "try_statement", "with_statement",
                      "match_statement", "pass_statement", "assert_statement",
                      "delete_statement", "global_statement",
                      "nonlocal_statement", "import_statement",
                      "import_from_statement", "future_import_statement",
                      "print_statement", "exec_statement",
                      "type_alias_statement", "function_definition",
                      "class_definition", "decorated_definition"},
        "expression": {"lambda", "await", "yield", "parenthesized_expression",
                       "generator_expression", "list_comprehension",
                       "dictionary_comprehension", "set_comprehension"},
    },
    "javascript": {
        "program": {"program"},
        "module": {"program"},
        "import": {"import_statement"},
        "export": {"export_statement"},
        "declaration": {"function_declaration", "generator_function_declaration",
                        "class_declaration", "lexical_declaration",
                        "variable_declaration"},
        "definition": {"function_declaration", "generator_function_declaration",
                       "class_declaration", "method_definition",
                       "field_definition"},
        "variable_declaration": {"variable_declaration", "lexical_declaration"},
        "function_declaration": {"function_declaration",
                                 "generator_function_declaration"},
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
        "assignment_expression": {"assignment_expression",
                                  "augmented_assignment_expression"},
        "call_expression": {"call_expression", "new_expression"},
        "member_expression": {"member_expression"},
        "subscript_expression": {"subscript_expression"},
        "binary_expression": {"binary_expression"},
        "unary_expression": {"unary_expression", "update_expression"},
        "conditional_expression": {"ternary_expression"},
        "string_literal": {"string", "template_string"},
        "numeric_literal": {"number"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"null", "undefined"},
        "array_literal": {"array"},
        "object_literal": {"object"},
        "decorator": {"decorator"},
        "annotation": {"decorator"},
        "identifier": {"identifier"},
        "comment": {"comment", "html_comment"},
        "statement": {"expression_statement", "return_statement",
                      "throw_statement", "break_statement",
                      "continue_statement", "if_statement",
                      "switch_statement", "for_statement", "for_in_statement",
                      "while_statement", "do_statement", "try_statement",
                      "with_statement", "labeled_statement", "empty_statement",
                      "debugger_statement", "statement_block",
                      "import_statement", "export_statement",
                      "lexical_declaration", "variable_declaration",
                      "function_declaration", "generator_function_declaration",
                      "class_declaration"},
        "expression": {"arrow_function", "function_expression",
                       "generator_function", "class", "await_expression",
                       "yield_expression", "parenthesized_expression",
                       "sequence_expression", "spread_element"},
    },
    "cpp": {
        "program": {"translation_unit"},
        "module": {"translation_unit"},
        "namespace": {"namespace_definition"},
        "import": {"preproc_include", "using_declaration"},
        "declaration": {"declaration", "field_declaration",
                        "template_declaration", "alias_declaration",
                        "type_definition", "static_assert_declaration",
                        "friend_declaration"},
        "definition": {"function_definition", "namespace_definition",
                       "concept_definition"},
        "variable_declaration": set(),  # computed by predicate
        "constant_declaration": set(),  # computed by predicate
        "type_declaration": {"type_definition", "alias_declaration"},
        "function_declaration": {"function_definition"},
        "method_declaration": set(),  # computed by predicate
        "class_declaration": {"class_specifier"},
        "struct_declaration": {"struct_specifier"},
        "enum_declaration": {"enum_specifier"},
        "field_declaration": {"field_declaration"},
        "type": {"primitive_type", "type_identifier", "sized_type_specifier",
                 "template_type", "qualified_identifier_type"},
        "generic_type": {"template_type"},
        "block": {"compound_statement"},
        "return_statement": {"return_statement", "co_return_statement"},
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
        "assignment_expression": {"assignment_expression"},
        "call_expression": {"call_expression"},
        "member_expression": {"field_expression"},
        "subscript_expression": {"subscript_expression"},
        "binary_expression": {"binary_expression"},
        "unary_expression": {"unary_expression", "update_expression",
                             "pointer_expression"},
        "conditional_expression": {"conditional_expression"},
        "string_literal": {"string_literal", "raw_string_literal",
                           "concatenated_string"},
        "numeric_literal": {"number_literal"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"null"},
        "array_literal": set(),
        "object_literal": {"initializer_list"},
        "annotation": {"attribute_declaration"},
        "attribute": {"attribute", "attribute_declaration"},
        "access_modifier": {"access_specifier"},
        "identifier": {"identifier"},
        "comment": {"comment"},
        "statement": {"expression_statement", "return_statement",
                      "co_return_statement", "co_yield_statement",
                      "throw_statement", "break_statement",
                      "continue_statement", "goto_statement", "if_statement",
                      "switch_statement", "case_statement", "for_statement",
                      "for_range_loop", "while_statement", "do_statement",
                      "try_statement", "labeled_statement",
                      "compound_statement", "attributed_statement",
                      "seh_try_statement", "seh_leave_statement"},
        "expression": {"cast_expression", "sizeof_expression",
                       "alignof_expression", "new_expression",
                       "delete_expression", "lambda_expression",
                       "parenthesized_expression", "comma_expression",
                       "co_await_expression", "fold_expression",
                       "compound_literal_expression", "requires_expression"},
    },
}


_TYPES["rust"] = {
    "program": {"source_file"},
    "module": {"source_file", "mod_item"},
    "namespace": {"mod_item"},
    "import": {"use_declaration", "extern_crate_declaration"},
    "declaration": {"function_item", "function_signature_item", "struct_item",
                    "enum_item", "union_item", "trait_item", "impl_item",
                    "type_item", "const_item", "static_item", "let_declaration",
                    "mod_item", "macro_definition", "use_declaration",
                    "extern_crate_declaration", "foreign_mod_item",
                    "associated_type"},
    "definition": {"function_item", "struct_item", "enum_item", "union_item",
                   "trait_item", "impl_item", "type_item", "const_item",
                   "static_item", "mod_item", "macro_definition"},
    "variable_declaration": {"let_declaration", "static_item"},
    "constant_declaration": {"const_item"},
    "type_declaration": {"type_item", "struct_item", "enum_item",
                         "union_item", "trait_item", "associated_type"},
    "function_declaration": {"function_item", "function_signature_item"},
    "method_declaration": set(),  # computed by predicate
    "class_declaration": {"struct_item", "impl_item"},
    "interface_declaration": {"trait_item"},
    "struct_declaration": {"struct_item"},
    "enum_declaration": {"enum_item"},
    "field_declaration": {"field_declaration"},
    "type": {"primitive_type", "type_identifier", "generic_type",
             "scoped_type_identifier", "reference_type", "pointer_type",
             "array_type", "tuple_type", "function_type", "unit_type",
             "never_type", "dynamic_type", "abstract_type", "bounded_type",
             "qualified_type"},
    "generic_type": {"generic_type", "generic_type_with_turbofish"},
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
    "assignment_expression": {"assignment_expression",
                              "compound_assignment_expr"},
    "call_expression": {"call_expression", "macro_invocation"},
    "member_expression": {"field_expression"},
    "subscript_expression": {"index_expression"},
    "binary_expression": {"binary_expression"},
    "unary_expression": {"unary_expression", "reference_expression"},
    "string_literal": {"string_literal", "raw_string_literal"},
    "numeric_literal": {"integer_literal", "float_literal"},
    "boolean_literal": {"boolean_literal"},
    "array_literal": {"array_expression"},
    "object_literal": {"struct_expression"},
    "annotation": {"attribute_item", "inner_attribute_item"},
    "attribute": {"attribute_item", "inner_attribute_item"},
    "access_modifier": {"visibility_modifier"},
    "identifier": {"identifier"},
    "comment": {"line_comment", "block_comment"},
    "statement": {"expression_statement", "let_declaration",
                  "empty_statement"},
    "expression": {"closure_expression", "await_expression", "try_expression",
                   "parenthesized_expression", "tuple_expression",
                   "range_expression", "type_cast_expression",
                   "unsafe_block", "async_block", "match_expression",
                   "if_expression", "for_expression", "while_expression",
                   "loop_expression", "return_expression",
                   "break_expression", "continue_expression",
                   "yield_expression", "unit_expression"},
}

_TYPES["java"] = {
    "program": {"program"},
    "module": {"program", "module_declaration"},
    "namespace": {"package_declaration"},
    "import": {"import_declaration"},
    "declaration": {"class_declaration", "interface_declaration",
                    "enum_declaration", "record_declaration",
                    "annotation_type_declaration", "method_declaration",
                    "constructor_declaration", "field_declaration",
                    "local_variable_declaration", "constant_declaration",
                    "package_declaration", "import_declaration",
                    "module_declaration"},
    "definition": {"class_declaration", "interface_declaration",
                   "enum_declaration", "record_declaration",
                   "annotation_type_declaration", "method_declaration",
                   "constructor_declaration"},
    "variable_declaration": {"local_variable_declaration",
                             "field_declaration"},
    "constant_declaration": {"constant_declaration"},
    "type_declaration": {"class_declaration", "interface_declaration",
                         "enum_declaration", "record_declaration",
                         "annotation_type_declaration"},
    "function_declaration": {"method_declaration", "constructor_declaration"},
    "method_declaration": {"method_declaration", "constructor_declaration"},
    "class_declaration": {"class_declaration", "record_declaration"},
    "interface_declaration": {"interface_declaration",
                              "annotation_type_declaration"},
    "struct_declaration": {"record_declaration"},
    "enum_declaration": {"enum_declaration"},
    "field_declaration": {"field_declaration"},
    "type": {"integral_type", "floating_point_type", "boolean_type",
             "void_type", "type_identifier", "scoped_type_identifier",
             "generic_type", "array_type", "annotated_type"},
    "generic_type": {"generic_type"},
    "block": {"block", "constructor_body"},
    "return_statement": {"return_statement"},
    "throw_statement": {"throw_statement"},
    "break_statement": {"break_statement"},
    "continue_statement": {"continue_statement"},
    "if_statement": {"if_statement"},
    "else_clause": set(),  # computed by predicate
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
                        "decimal_floating_point_literal",
                        "hex_floating_point_literal"},
    "boolean_literal": {"true", "false"},
    "null_literal": {"null_literal"},
    "array_literal": {"array_initializer"},
    "object_literal": set(),
    "annotation": {"annotation", "marker_annotation"},
    "decorator": {"annotation", "marker_annotation"},
    "attribute": {"annotation", "marker_annotation"},
    "access_modifier": set(),  # computed by predicate
    "identifier": {"identifier"},
    "comment": {"line_comment", "block_comment"},
    "statement": {"expression_statement", "return_statement",
                  "throw_statement", "break_statement", "continue_statement",
                  "if_statement", "switch_expression", "for_statement",
                  "enhanced_for_statement", "while_statement", "do_statement",
                  "try_statement", "try_with_resources_statement",
                  "labeled_statement", "synchronized_statement",
                  "assert_statement", "yield_statement",
                  "local_variable_declaration", "block"},
    "expression": {"lambda_expression", "cast_expression",
                   "array_creation_expression", "parenthesized_expression",
                   "method_reference", "class_literal", "this",
                   "switch_expression"},
}

_TYPES["go"] = {
    "program": {"source_file"},
    "module": {"source_file"},
    "namespace": {"package_clause"},
    "import": {"import_declaration"},
    "declaration": {"function_declaration", "method_declaration",
                    "var_declaration", "const_declaration",
                    "type_declaration", "short_var_declaration",
                    "import_declaration"},
    "definition": {"function_declaration", "method_declaration",
                   "type_declaration"},
    "variable_declaration": {"var_declaration", "short_var_declaration"},
    "constant_declaration": {"const_declaration"},
    "type_declaration": {"type_declaration"},
    "function_declaration": {"function_declaration"},
    "method_declaration": {"method_declaration"},
    "class_declaration": set(),  # computed by predicate (struct types)
    "interface_declaration": set(),  # computed by predicate
    "struct_declaration": set(),  # computed by predicate
    "field_declaration": {"field_declaration"},
    "type": {"type_identifier", "qualified_type", "pointer_type",
             "array_type", "slice_type", "map_type", "channel_type",
             "function_type", "struct_type", "interface_type",
             "generic_type", "parenthesized_type",
             "implicit_length_array_type"},
    "generic_type": {"generic_type"},
    "block": {"block"},
    "return_statement": {"return_statement"},
    "break_statement": {"break_statement"},
    "continue_statement": {"continue_statement"},
    "if_statement": {"if_statement"},
    "else_clause": set(),  # computed by predicate
    "switch_statement": {"expression_switch_statement",
                         "type_switch_statement", "select_statement"},
    "case_clause": {"expression_case", "type_case", "default_case",
                    "communication_case"},
    "for_statement": {"for_statement"},
    "assignment_expression": {"assignment_statement",
                              "short_var_declaration"},
    "call_expression": {"call_expression"},
    "member_expression": {"selector_expression"},
    "subscript_expression": {"index_expression", "slice_expression"},
    "binary_expression": {"binary_expression"},
    "unary_expression": {"unary_expression", "inc_statement",
                         "dec_statement"},
    "string_literal": {"interpreted_string_literal", "raw_string_literal",
                       "rune_literal"},
    "numeric_literal": {"int_literal", "float_literal", "imaginary_literal"},
    "boolean_literal": {"true", "false"},
    "null_literal": {"nil"},
    "array_literal": set(),  # computed by predicate
    "object_literal": {"composite_literal"},
    "identifier": {"identifier"},
    "comment": {"comment"},
    "statement": {"expression_statement", "return_statement",
                  "break_statement", "continue_statement", "goto_statement",
                  "fallthrough_statement", "if_statement", "for_statement",
                  "expression_switch_statement", "type_switch_statement",
                  "select_statement", "labeled_statement", "go_statement",
                  "defer_statement", "send_statement", "inc_statement",
                  "dec_statement", "assignment_statement",
                  "short_var_declaration", "var_declaration",
                  "const_declaration", "type_declaration", "empty_statement",
                  "block"},
    "expression": {"func_literal", "parenthesized_expression",
                   "type_assertion_expression", "type_conversion_expression",
                   "type_instantiation_expression", "composite_literal"},
}

_TYPES["haskell"] = {
    "program": {"haskell"},
    "module": {"haskell"},
    "namespace": {"header"},
    "import": {"import"},
    "export": {"exports"},
    "declaration": {"function", "bind", "signature", "data_type", "newtype",
                    "type_synomym", "class", "instance", "type_family",
                    "type_instance", "data_family", "data_instance",
                    "foreign_import", "foreign_export", "pattern_synonym",
                    "deriving_instance", "fixity"},
    "definition": {"function", "bind", "data_type", "newtype",
                   "type_synomym", "class", "instance"},
    "variable_declaration": {"bind"},
    "type_declaration": {"data_type", "newtype", "type_synomym",
                         "type_family", "data_family", "signature"},
    "function_declaration": {"function"},
    "method_declaration": set(),  # computed by predicate
    "class_declaration": {"class"},
    "interface_declaration": {"class"},
    "struct_declaration": {"data_type", "newtype"},
    "enum_declaration": set(),
    "field_declaration": {"field"},
    "block": {"do", "local_binds"},
    "if_statement": {"conditional", "multi_way_if"},
    "switch_statement": {"case", "lambda_case", "lambda_cases"},
    "case_clause": {"alternative"},
    "call_expression": {"apply"},
    "member_expression": {"projection"},
    "binary_expression": {"infix"},
    "unary_expression": {"negation"},
    "conditional_expression": {"conditional"},
    "string_literal": {"string", "char"},
    "numeric_literal": {"integer", "float"},
    "array_literal": {"list", "empty_list"},
    "object_literal": {"record"},
    "annotation": {"pragma"},
    "attribute": {"pragma"},
    "identifier": {"variable", "name", "constructor"},
    "comment": {"comment", "haddock"},
    "statement": {"exp", "bind", "let"},
    "expression": {"lambda", "let_in", "do", "parens", "tuple",
                   "list_comprehension", "arithmetic_sequence",
                   "left_section", "right_section", "case"},
}

_EXPR_PARTS = ["assignment_expression", "call_expression", "member_expression",
               "subscript_expression", "binary_expression", "unary_expression",
               "conditional_expression"]
_LIT_PARTS = ["string_literal", "numeric_literal", "boolean_literal",
              "null_literal", "array_literal", "object_literal"]

for _lang, _m in _TYPES.items():
    _m["expression"] = set(_m.get("expression", set()))
    for _p in _EXPR_PARTS:
        _m["expression"] |= _m.get(_p, set())
    _m["literal"] = set()
    for _p in _LIT_PARTS:
        _m["literal"] |= _m.get(_p, set())
    if _lang == "cpp":
        _m["literal"] |= {"char_literal", "user_defined_literal"}
    if _lang == "rust":
        _m["literal"] |= {"char_literal", "negative_literal"}
    if _lang == "haskell":
        _m["literal"] |= {"unit"}


def _python_in_class(node):
    p = node.parent
    if p is not None and p.type == "decorated_definition":
        p = p.parent
    if p is None or p.type != "block":
        return False
    pp = p.parent
    return pp is not None and pp.type == "class_definition"


def _cpp_has_function_declarator(node):
    stack = [c for c in node.children]
    while stack:
        c = stack.pop()
        if c.type == "function_declarator":
            return True
        if c.type in ("compound_statement", "initializer_list",
                      "argument_list", "field_declaration_list"):
            continue
        if c.type.endswith("declarator"):
            stack.extend(c.children)
    return False


def _cpp_is_const(node):
    for c in node.children:
        if c.type == "type_qualifier" and c.text in (b"const", b"constexpr"):
            return True
    return False


def _cpp_method(node):
    if node.type not in ("function_definition", "field_declaration",
                         "declaration", "template_declaration"):
        return False
    if node.type == "function_definition":
        p = node.parent
        if p is not None and p.type == "template_declaration":
            p = p.parent
        if p is not None and p.type == "field_declaration_list":
            return True
        # out-of-class definition: declarator name is qualified
        d = node.child_by_field_name("declarator")
        while d is not None and d.type != "function_declarator":
            d = d.child_by_field_name("declarator")
        if d is not None:
            n = d.child_by_field_name("declarator")
            return n is not None and n.type == "qualified_identifier"
        return False
    if node.type == "field_declaration":
        return _cpp_has_function_declarator(node)
    return False


def matches(selector, node, lang):
    t = node.type
    if selector == "access_modifier" and lang == "java":
        p = node.parent
        return (not node.is_named and t in ("public", "private", "protected")
                and p is not None and p.type == "modifiers")
    if selector == "operator" and lang == "haskell":
        p = node.parent
        return (t in ("operator", "constructor_operator") and p is not None
                and p.type in ("infix", "left_section", "right_section"))
    if selector == "operator":
        if node.is_named:
            return False
        p = node.parent
        return (t in OPERATOR_TOKENS and p is not None
                and p.type in OPERATOR_PARENTS)
    if not node.is_named:
        return False
    if selector == "parameter":
        p = node.parent
        if p is None or t == "comment":
            return False
        if lang == "rust":
            return p.type in ("parameters", "closure_parameters") and \
                t not in ("attribute_item",)
        if lang == "java":
            return p.type == "formal_parameters"
        if lang == "go":
            return p.type == "parameter_list"
        if lang == "haskell":
            return p.type == "patterns"
        return p.type in ("parameters", "lambda_parameters",
                          "formal_parameters", "parameter_list",
                          "template_parameter_list") or (
            lang == "javascript" and p.type == "arrow_function"
            and p.child_by_field_name("parameter") == node)
    if selector == "argument":
        p = node.parent
        if p is None or t == "comment":
            return False
        if lang == "haskell":
            return p.type == "apply" and \
                p.child_by_field_name("argument") == node
        if lang == "rust" and p.type == "token_tree":
            pp = p.parent
            return pp is not None and pp.type == "macro_invocation"
        return p.type in ("argument_list", "arguments")
    if lang == "python" and selector == "method_declaration":
        return t == "function_definition" and _python_in_class(node)
    if lang == "javascript" and selector == "constant_declaration":
        return t == "lexical_declaration" and node.children and \
            node.children[0].type == "const"
    if lang == "cpp":
        if selector == "method_declaration":
            return _cpp_method(node)
        if selector == "variable_declaration":
            return t == "declaration" and not _cpp_has_function_declarator(node)
        if selector == "constant_declaration":
            return (t == "declaration" and _cpp_is_const(node)
                    and not _cpp_has_function_declarator(node))
    if lang == "rust" and selector == "method_declaration":
        if t not in ("function_item", "function_signature_item"):
            return False
        p = node.parent
        if p is None or p.type != "declaration_list":
            return False
        pp = p.parent
        return pp is not None and pp.type in ("impl_item", "trait_item")
    if lang == "java":
        if selector == "else_clause":
            return _is_else_branch(node)
    if lang == "go":
        if selector == "else_clause":
            return _is_else_branch(node)
        if selector in ("struct_declaration", "class_declaration",
                        "interface_declaration"):
            if t != "type_spec":
                return False
            ty = node.child_by_field_name("type")
            want = "interface_type" if selector == "interface_declaration" \
                else "struct_type"
            return ty is not None and ty.type == want
        if selector == "array_literal":
            if t != "composite_literal":
                return False
            ty = node.child_by_field_name("type")
            return ty is not None and ty.type in (
                "array_type", "slice_type", "implicit_length_array_type")
    if lang == "haskell" and selector == "method_declaration":
        if t not in ("function", "bind", "signature"):
            return False
        p = node.parent
        return p is not None and p.type in ("class_declarations",
                                            "instance_declarations")
    return t in _TYPES.get(lang, {}).get(selector, ())


def _is_else_branch(node):
    p = node.parent
    if p is None or p.type != "if_statement":
        return False
    return p.child_by_field_name("alternative") == node


def find_nodes(selector, tree, lang):
    out = []
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        if matches(selector, n, lang):
            out.append(n)
        stack.extend(reversed(n.children))
    return out
