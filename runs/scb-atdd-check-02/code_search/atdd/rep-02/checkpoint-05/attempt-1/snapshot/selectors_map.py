"""Generic AST node-type selectors mapped onto tree-sitter grammars.

Supported grammars: python, javascript, cpp, rust, java, go, haskell.
"""

SELECTOR_TYPES = (
    "program", "module", "namespace", "import", "export", "declaration", "definition",
    "variable_declaration", "constant_declaration", "type_declaration", "function_declaration",
    "method_declaration", "class_declaration", "interface_declaration", "struct_declaration",
    "enum_declaration", "field_declaration", "type", "generic_type", "parameter", "argument",
    "block", "statement", "return_statement", "throw_statement", "break_statement",
    "continue_statement", "if_statement", "else_clause", "switch_statement", "case_clause",
    "for_statement", "while_statement", "do_while_statement", "try_statement", "catch_clause",
    "finally_clause", "expression", "assignment_expression", "call_expression",
    "member_expression", "subscript_expression", "binary_expression", "unary_expression",
    "conditional_expression", "literal", "string_literal", "numeric_literal", "boolean_literal",
    "null_literal", "array_literal", "object_literal", "annotation", "decorator", "attribute",
    "access_modifier", "operator", "identifier", "comment",
)

# Plain node-type mappings: selector -> {language: set of tree-sitter named node types}.
_TYPES = {
    "program": {
        "python": {"module"}, "javascript": {"program"}, "cpp": {"translation_unit"},
    },
    "module": {
        "python": {"module"}, "javascript": {"program"}, "cpp": {"translation_unit"},
    },
    "namespace": {"cpp": {"namespace_definition"}},
    "import": {
        "python": {"import_statement", "import_from_statement", "future_import_statement"},
        "javascript": {"import_statement"},
        "cpp": {"preproc_include", "using_declaration"},
    },
    "export": {"javascript": {"export_statement"}},
    "type_declaration": {
        "python": {"type_alias_statement"},
        "cpp": {"type_definition", "alias_declaration"},
    },
    "class_declaration": {
        "python": {"class_definition"},
        "javascript": {"class_declaration", "class"},
        "cpp": {"class_specifier"},
    },
    "struct_declaration": {"cpp": {"struct_specifier", "union_specifier"}},
    "enum_declaration": {"cpp": {"enum_specifier"}},
    "type": {
        "python": {"type"},
        "cpp": {
            "primitive_type", "type_identifier", "sized_type_specifier", "template_type",
            "qualified_type", "type_descriptor",
        },
    },
    "generic_type": {"python": {"generic_type"}, "cpp": {"template_type"}},
    "block": {
        "python": {"block"}, "javascript": {"statement_block"}, "cpp": {"compound_statement"},
    },
    "return_statement": {
        "python": {"return_statement"},
        "javascript": {"return_statement"},
        "cpp": {"return_statement", "co_return_statement"},
    },
    "throw_statement": {
        "python": {"raise_statement"}, "javascript": {"throw_statement"}, "cpp": {"throw_statement"},
    },
    "break_statement": {
        "python": {"break_statement"}, "javascript": {"break_statement"}, "cpp": {"break_statement"},
    },
    "continue_statement": {
        "python": {"continue_statement"},
        "javascript": {"continue_statement"},
        "cpp": {"continue_statement"},
    },
    "if_statement": {
        "python": {"if_statement"}, "javascript": {"if_statement"}, "cpp": {"if_statement"},
    },
    "else_clause": {
        "python": {"else_clause", "elif_clause"},
        "javascript": {"else_clause"},
        "cpp": {"else_clause"},
    },
    "switch_statement": {
        "python": {"match_statement"},
        "javascript": {"switch_statement"},
        "cpp": {"switch_statement"},
    },
    "case_clause": {
        "python": {"case_clause"},
        "javascript": {"switch_case", "switch_default"},
        "cpp": {"case_statement"},
    },
    "for_statement": {
        "python": {"for_statement"},
        "javascript": {"for_statement", "for_in_statement"},
        "cpp": {"for_statement", "for_range_loop"},
    },
    "while_statement": {
        "python": {"while_statement"}, "javascript": {"while_statement"}, "cpp": {"while_statement"},
    },
    "do_while_statement": {"javascript": {"do_statement"}, "cpp": {"do_statement"}},
    "try_statement": {
        "python": {"try_statement"}, "javascript": {"try_statement"}, "cpp": {"try_statement"},
    },
    "catch_clause": {
        "python": {"except_clause", "except_group_clause"},
        "javascript": {"catch_clause"},
        "cpp": {"catch_clause"},
    },
    "finally_clause": {"python": {"finally_clause"}, "javascript": {"finally_clause"}},
    "assignment_expression": {
        "python": {"assignment", "augmented_assignment", "named_expression"},
        "javascript": {"assignment_expression", "augmented_assignment_expression"},
        "cpp": {"assignment_expression"},
    },
    "call_expression": {
        "python": {"call"},
        "javascript": {"call_expression", "new_expression"},
        "cpp": {"call_expression"},
    },
    "member_expression": {
        "python": {"attribute"}, "javascript": {"member_expression"}, "cpp": {"field_expression"},
    },
    "subscript_expression": {
        "python": {"subscript"},
        "javascript": {"subscript_expression"},
        "cpp": {"subscript_expression"},
    },
    "binary_expression": {
        "python": {"binary_operator", "boolean_operator", "comparison_operator"},
        "javascript": {"binary_expression"},
        "cpp": {"binary_expression"},
    },
    "unary_expression": {
        "python": {"unary_operator", "not_operator"},
        "javascript": {"unary_expression", "update_expression"},
        "cpp": {"unary_expression", "update_expression", "pointer_expression"},
    },
    "conditional_expression": {
        "python": {"conditional_expression"},
        "javascript": {"ternary_expression"},
        "cpp": {"conditional_expression"},
    },
    "string_literal": {
        "python": {"string", "concatenated_string"},
        "javascript": {"string", "template_string"},
        "cpp": {"string_literal", "raw_string_literal", "char_literal", "concatenated_string"},
    },
    "numeric_literal": {
        "python": {"integer", "float"}, "javascript": {"number"}, "cpp": {"number_literal"},
    },
    "boolean_literal": {
        "python": {"true", "false"}, "javascript": {"true", "false"}, "cpp": {"true", "false"},
    },
    "null_literal": {
        "python": {"none"}, "javascript": {"null", "undefined"}, "cpp": {"null", "nullptr"},
    },
    "array_literal": {
        "python": {"list"}, "javascript": {"array"}, "cpp": {"initializer_list"},
    },
    "object_literal": {"python": {"dictionary"}, "javascript": {"object"}},
    "annotation": {"python": {"type"}},
    "decorator": {"python": {"decorator"}, "javascript": {"decorator"}},
    "attribute": {"cpp": {"attribute_declaration"}},
    "access_modifier": {"cpp": {"access_specifier"}},
    "identifier": {
        "python": {"identifier"},
        "javascript": {
            "identifier", "property_identifier", "shorthand_property_identifier",
            "private_property_identifier", "statement_identifier",
        },
        "cpp": {
            "identifier", "field_identifier", "type_identifier", "namespace_identifier",
            "statement_identifier",
        },
    },
    "comment": {"python": {"comment"}, "javascript": {"comment"}, "cpp": {"comment"}},
}

# Additional mappings for rust / java / go / haskell, merged into _TYPES below.
_NEW_TYPES = {
    "program": {"rust": {"source_file"}, "java": {"program"}, "go": {"source_file"},
                "haskell": {"haskell"}},
    "module": {"rust": {"source_file", "mod_item"}, "java": {"program"}, "go": {"source_file"},
               "haskell": {"haskell"}},
    "namespace": {"rust": {"mod_item"}, "java": {"package_declaration"},
                  "go": {"package_clause"}, "haskell": {"header"}},
    "import": {"rust": {"use_declaration", "extern_crate_declaration"},
               "java": {"import_declaration"}, "go": {"import_declaration"},
               "haskell": {"import"}},
    "export": {"haskell": {"exports"}},
    "type_declaration": {"rust": {"type_item"}, "go": {"type_declaration"},
                         "haskell": {"type_synonym", "data_type", "newtype"}},
    "function_declaration": {"rust": {"function_item", "function_signature_item"},
                             "go": {"function_declaration", "method_declaration"},
                             "haskell": {"function", "signature"}},
    "class_declaration": {"java": {"class_declaration", "record_declaration"},
                          "haskell": {"class"}},
    "interface_declaration": {"rust": {"trait_item"},
                              "java": {"interface_declaration", "annotation_type_declaration"},
                              "go": {"interface_type"}, "haskell": {"class"}},
    "struct_declaration": {"rust": {"struct_item", "union_item"}, "go": {"struct_type"},
                           "java": {"record_declaration"}},
    "enum_declaration": {"rust": {"enum_item"}, "java": {"enum_declaration"},
                         "haskell": {"data_type"}},
    "field_declaration": {"rust": {"field_declaration"}, "java": {"field_declaration"},
                          "go": {"field_declaration"}, "haskell": {"field"}},
    "constant_declaration": {"rust": {"const_item", "static_item"},
                             "go": {"const_declaration"}},
    "variable_declaration": {"rust": {"let_declaration", "static_item"},
                             "java": {"local_variable_declaration"},
                             "go": {"var_declaration", "short_var_declaration"}},
    "type": {"rust": {"primitive_type", "type_identifier", "generic_type", "reference_type",
                      "scoped_type_identifier", "array_type", "tuple_type", "pointer_type"},
             "java": {"integral_type", "floating_point_type", "boolean_type", "void_type",
                      "type_identifier", "generic_type", "array_type", "scoped_type_identifier"},
             "go": {"type_identifier", "qualified_type", "pointer_type", "slice_type",
                    "array_type", "map_type", "channel_type", "function_type", "generic_type"},
             "haskell": {"signature"}},
    "generic_type": {"rust": {"generic_type"}, "java": {"generic_type"},
                     "go": {"generic_type"}},
    "block": {"rust": {"block"}, "java": {"block"}, "go": {"block"}, "haskell": {"do"}},
    "return_statement": {"rust": {"return_expression"}, "java": {"return_statement"},
                         "go": {"return_statement"}},
    "throw_statement": {"java": {"throw_statement"}},
    "break_statement": {"rust": {"break_expression"}, "java": {"break_statement"},
                        "go": {"break_statement"}},
    "continue_statement": {"rust": {"continue_expression"}, "java": {"continue_statement"},
                           "go": {"continue_statement"}},
    "if_statement": {"rust": {"if_expression"}, "java": {"if_statement"},
                     "go": {"if_statement"}, "haskell": {"conditional"}},
    "else_clause": {"rust": {"else_clause"}},
    "switch_statement": {"rust": {"match_expression"},
                         "java": {"switch_expression", "switch_statement"},
                         "go": {"expression_switch_statement", "type_switch_statement",
                                "select_statement"},
                         "haskell": {"case"}},
    "case_clause": {"rust": {"match_arm"},
                    "java": {"switch_block_statement_group", "switch_rule"},
                    "go": {"expression_case", "type_case", "default_case",
                           "communication_case"},
                    "haskell": {"alternative"}},
    "for_statement": {"rust": {"for_expression"},
                      "java": {"for_statement", "enhanced_for_statement"},
                      "go": {"for_statement"}},
    "while_statement": {"rust": {"while_expression", "loop_expression"},
                        "java": {"while_statement"}},
    "do_while_statement": {"java": {"do_statement"}},
    "try_statement": {"java": {"try_statement", "try_with_resources_statement"}},
    "catch_clause": {"java": {"catch_clause"}},
    "finally_clause": {"java": {"finally_clause"}},
    "assignment_expression": {"rust": {"assignment_expression", "compound_assignment_expr"},
                              "java": {"assignment_expression"},
                              "go": {"assignment_statement"}},
    "call_expression": {"rust": {"call_expression", "macro_invocation"},
                        "java": {"method_invocation", "object_creation_expression"},
                        "go": {"call_expression"}, "haskell": {"apply"}},
    "member_expression": {"rust": {"field_expression"}, "java": {"field_access"},
                          "go": {"selector_expression"}},
    "subscript_expression": {"rust": {"index_expression"}, "java": {"array_access"},
                             "go": {"index_expression", "slice_expression"}},
    "binary_expression": {"rust": {"binary_expression"}, "java": {"binary_expression"},
                          "go": {"binary_expression"}, "haskell": {"infix"}},
    "unary_expression": {"rust": {"unary_expression", "reference_expression"},
                         "java": {"unary_expression", "update_expression"},
                         "go": {"unary_expression", "inc_statement", "dec_statement"},
                         "haskell": {"negation"}},
    "conditional_expression": {"java": {"ternary_expression"}, "haskell": {"conditional"}},
    "string_literal": {"rust": {"string_literal", "raw_string_literal", "char_literal"},
                       "java": {"string_literal", "character_literal", "text_block"},
                       "go": {"interpreted_string_literal", "raw_string_literal",
                              "rune_literal"},
                       "haskell": {"string", "char"}},
    "numeric_literal": {"rust": {"integer_literal", "float_literal"},
                        "java": {"decimal_integer_literal", "hex_integer_literal",
                                 "octal_integer_literal", "binary_integer_literal",
                                 "decimal_floating_point_literal",
                                 "hex_floating_point_literal"},
                        "go": {"int_literal", "float_literal", "imaginary_literal"},
                        "haskell": {"integer", "float"}},
    "boolean_literal": {"rust": {"boolean_literal"}, "java": {"true", "false"},
                        "go": {"true", "false"}},
    "null_literal": {"java": {"null_literal"}, "go": {"nil"}},
    "array_literal": {"rust": {"array_expression"}, "java": {"array_initializer"},
                      "go": {"composite_literal"}, "haskell": {"list"}},
    "object_literal": {"rust": {"struct_expression"}},
    "annotation": {"java": {"annotation", "marker_annotation"}},
    "decorator": {"java": {"annotation", "marker_annotation"}},
    "attribute": {"rust": {"attribute_item", "inner_attribute_item"}},
    "access_modifier": {"rust": {"visibility_modifier"}},
    "identifier": {"rust": {"identifier", "field_identifier", "type_identifier"},
                   "java": {"identifier", "type_identifier"},
                   "go": {"identifier", "field_identifier", "type_identifier",
                          "package_identifier"},
                   "haskell": {"variable", "constructor", "name"}},
    "comment": {"rust": {"line_comment", "block_comment"},
                "java": {"line_comment", "block_comment"},
                "go": {"comment"}, "haskell": {"comment", "haddock", "pragma"}},
}
for _sel, _by_lang in _NEW_TYPES.items():
    _TYPES.setdefault(_sel, {}).update(_by_lang)

_LITERALS = (
    "string_literal", "numeric_literal", "boolean_literal", "null_literal",
    "array_literal", "object_literal",
)
_EXPRESSIONS = (
    "assignment_expression", "call_expression", "member_expression", "subscript_expression",
    "binary_expression", "unary_expression", "conditional_expression",
) + _LITERALS
_EXTRA_EXPRESSIONS = {
    "python": {"parenthesized_expression", "lambda", "await", "list_comprehension",
               "dictionary_comprehension", "set_comprehension", "generator_expression",
               "tuple", "set"},
    "javascript": {"parenthesized_expression", "arrow_function", "function_expression",
                   "await_expression", "yield_expression", "sequence_expression"},
    "cpp": {"parenthesized_expression", "lambda_expression", "cast_expression",
            "sizeof_expression", "new_expression", "delete_expression", "throw_expression"},
    "rust": {"parenthesized_expression", "closure_expression", "await_expression",
             "try_expression", "range_expression", "tuple_expression", "type_cast_expression",
             "if_expression", "match_expression", "block"},
    "java": {"parenthesized_expression", "lambda_expression", "cast_expression",
             "instanceof_expression", "method_reference", "object_creation_expression",
             "array_creation_expression", "switch_expression"},
    "go": {"parenthesized_expression", "func_literal", "type_assertion_expression",
           "type_conversion_expression"},
    "haskell": {"lambda", "let_in", "do", "case", "tuple", "parens", "left_section",
                "right_section", "list_comprehension"},
}

_PARAM_PARENTS = {"parameters", "lambda_parameters", "formal_parameters", "parameter_list",
                  "closure_parameters", "inferred_parameters"}
_ARG_PARENTS = {"argument_list", "arguments"}
_FUNC_DECLARATORS = {"function_declarator"}


def _types(selector, lang):
    return _TYPES.get(selector, {}).get(lang, set())


def _has_function_declarator(node):
    decl = node.child_by_field_name("declarator")
    while decl is not None:
        if decl.type in _FUNC_DECLARATORS:
            return True
        decl = decl.child_by_field_name("declarator")
    return False


def _python_in_class(node):
    """True when a python def/assignment is directly in a class body."""
    parent = node.parent
    if parent is not None and parent.type == "decorated_definition":
        parent = parent.parent
    return parent is not None and parent.type == "block" and parent.parent is not None \
        and parent.parent.type == "class_definition"


def _is_const(node):
    for ch in node.named_children:
        if ch.type == "type_qualifier" and ch.text == b"const":
            return True
    return False


def _match(selector, node, lang):
    t = node.type
    if selector == "operator":
        parent = node.parent
        if parent is None:
            return False
        for field in ("operator", "operators"):
            for ch in parent.children_by_field_name(field):
                if ch.id == node.id:
                    return True
        return False
    if not node.is_named:
        return False
    if t in _types(selector, lang):
        return True

    if selector == "parameter":
        parent = node.parent
        return parent is not None and parent.type in _PARAM_PARENTS and t != "comment"
    if selector == "argument":
        parent = node.parent
        return parent is not None and parent.type in _ARG_PARENTS and t != "comment"
    if selector == "statement":
        if t.endswith("_statement") or t == "expression_statement":
            return True
        if lang == "rust":
            return t in {"let_declaration", "empty_statement"}
        if lang == "go":
            parent = node.parent
            return parent is not None and parent.type == "statement_list" and t != "comment"
        if lang == "java":
            return t == "local_variable_declaration"
        return False
    if selector == "literal":
        return any(t in _types(s, lang) for s in _LITERALS)
    if selector == "expression":
        return t in _EXTRA_EXPRESSIONS.get(lang, set()) or any(
            t in _types(s, lang) for s in _EXPRESSIONS
        )
    if selector == "throw_statement":
        if lang == "cpp" and t == "expression_statement":
            kids = node.named_children
            return bool(kids) and kids[0].type == "throw_expression"
        return False
    if selector == "function_declaration":
        if lang == "python":
            return t == "function_definition"
        if lang == "javascript":
            return t in {"function_declaration", "generator_function_declaration"}
        if lang == "java":
            return t in {"method_declaration", "constructor_declaration"}
        if lang == "cpp":
            return t == "function_definition" or (
                t in {"declaration", "field_declaration"} and _has_function_declarator(node)
            )
        return False
    if selector == "method_declaration":
        if lang == "python":
            return t == "function_definition" and _python_in_class(node)
        if lang == "javascript":
            return t == "method_definition"
        if lang == "java":
            return t in {"method_declaration", "constructor_declaration"}
        if lang == "go":
            return t == "method_declaration"
        if lang == "rust":
            parent = node.parent
            return t in {"function_item", "function_signature_item"} and parent is not None \
                and parent.type == "declaration_list"
        if lang == "haskell":
            parent = node.parent
            return t in {"function", "bind", "signature"} and parent is not None \
                and parent.type in {"class_declarations", "instance_declarations"}
        if lang == "cpp":
            parent = node.parent
            in_class = parent is not None and parent.type == "field_declaration_list"
            return in_class and (
                t == "function_definition"
                or (t in {"field_declaration", "declaration"} and _has_function_declarator(node))
            )
        return False
    if selector == "field_declaration":
        if lang == "python":
            if t != "expression_statement" or not _python_in_class(node):
                return False
            kids = node.named_children
            return bool(kids) and kids[0].type == "assignment"
        if lang == "javascript":
            return t == "field_definition"
        if lang == "cpp":
            return t == "field_declaration" and not _has_function_declarator(node)
        return False
    if selector == "variable_declaration":
        if lang == "python":
            if t != "expression_statement" or _python_in_class(node):
                return False
            kids = node.named_children
            return bool(kids) and kids[0].type == "assignment"
        if lang == "javascript":
            return t in {"variable_declaration", "lexical_declaration"}
        if lang == "cpp":
            return t == "declaration" and not _has_function_declarator(node)
        return False
    if selector == "constant_declaration":
        if lang == "javascript":
            return t == "lexical_declaration" and node.children and node.children[0].type == "const"
        if lang == "cpp":
            return t == "declaration" and not _has_function_declarator(node) and _is_const(node)
        if lang == "java" and t in {"field_declaration", "local_variable_declaration"}:
            mods = [c for c in node.named_children if c.type == "modifiers"]
            return bool(mods) and b"final" in mods[0].text.split()
        return False
    if selector == "interface_declaration":
        return False
    if selector in ("declaration", "definition"):
        subs = (
            ("function_declaration", "class_declaration", "method_declaration")
            if selector == "definition"
            else (
                "variable_declaration", "constant_declaration", "type_declaration",
                "function_declaration", "method_declaration", "class_declaration",
                "struct_declaration", "enum_declaration", "field_declaration",
            )
        )
        if selector == "definition":
            if lang == "cpp":
                if t == "function_definition":
                    return True
                if t in {"class_specifier", "struct_specifier", "union_specifier", "enum_specifier"}:
                    return node.child_by_field_name("body") is not None
                return t == "namespace_definition"
        return any(_match(s, node, lang) for s in subs)
    return False


def find_nodes(selector, tree, lang):
    """Return every node (pre-order) of `tree` matching `selector` for language `lang`."""
    found = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if _match(selector, node, lang):
            found.append(node)
        stack.extend(reversed(node.children))
    return found
