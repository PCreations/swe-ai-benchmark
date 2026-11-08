"""Language-independent AST node selectors mapped onto tree-sitter node types."""

_ROOTS = {"python": {"module"}, "javascript": {"program"}, "cpp": {"translation_unit"}}

_STRING = {"python": {"string"}, "javascript": {"string", "template_string"},
           "cpp": {"string_literal", "raw_string_literal", "char_literal"}}
_NUMERIC = {"python": {"integer", "float"}, "javascript": {"number"}, "cpp": {"number_literal"}}
_BOOLEAN = {"python": {"true", "false"}, "javascript": {"true", "false"}, "cpp": {"true", "false"}}
_NULL = {"python": {"none"}, "javascript": {"null", "undefined"}, "cpp": {"null"}}
_ARRAY = {"python": {"list"}, "javascript": {"array"}, "cpp": {"initializer_list"}}
_OBJECT = {"python": {"dictionary"}, "javascript": {"object"}, "cpp": set()}

_CALL = {"python": {"call"}, "javascript": {"call_expression", "new_expression"},
         "cpp": {"call_expression"}}
_MEMBER = {"python": {"attribute"}, "javascript": {"member_expression"}, "cpp": {"field_expression"}}
_SUBSCRIPT = {"python": {"subscript"}, "javascript": {"subscript_expression"},
              "cpp": {"subscript_expression"}}
_BINARY = {"python": {"binary_operator", "boolean_operator", "comparison_operator"},
           "javascript": {"binary_expression"}, "cpp": {"binary_expression"}}
_UNARY = {"python": {"unary_operator", "not_operator"},
          "javascript": {"unary_expression", "update_expression"},
          "cpp": {"unary_expression", "update_expression", "pointer_expression"}}
_CONDITIONAL = {"python": {"conditional_expression"}, "javascript": {"ternary_expression"},
                "cpp": {"conditional_expression"}}
_ASSIGN = {"python": {"assignment", "augmented_assignment", "named_expression"},
           "javascript": {"assignment_expression", "augmented_assignment_expression"},
           "cpp": {"assignment_expression"}}

_IDENTIFIER = {"python": {"identifier"},
               "javascript": {"identifier", "property_identifier",
                              "shorthand_property_identifier", "private_property_identifier"},
               "cpp": {"identifier", "field_identifier", "type_identifier", "namespace_identifier"}}


def _union(*maps):
    out = {}
    for lang in ("python", "javascript", "cpp"):
        s = set()
        for m in maps:
            s |= m.get(lang, set())
        out[lang] = s
    return out


_LITERAL = _union(_STRING, _NUMERIC, _BOOLEAN, _NULL, _ARRAY, _OBJECT,
                  {"python": {"tuple", "set", "concatenated_string"},
                   "javascript": {"regex"}, "cpp": {"concatenated_string"}})

_EXPRESSION_EXTRA = {
    "python": {"lambda", "await", "list_comprehension", "dictionary_comprehension",
               "set_comprehension", "generator_expression", "parenthesized_expression"},
    "javascript": {"arrow_function", "function_expression", "await_expression",
                   "parenthesized_expression", "sequence_expression", "yield_expression"},
    "cpp": {"lambda_expression", "parenthesized_expression", "cast_expression",
            "sizeof_expression", "new_expression", "delete_expression", "comma_expression"},
}
_EXPRESSION = _union(_CALL, _MEMBER, _SUBSCRIPT, _BINARY, _UNARY, _CONDITIONAL, _ASSIGN,
                     _LITERAL, _EXPRESSION_EXTRA)


def _types(mapping):
    return {lang: (frozenset(types), None) for lang, types in mapping.items()}


def _parent_type(node):
    p = node.parent
    return p.type if p is not None else None


def _is_py_method_any(node):
    p = node.parent
    while p is not None and p.type == "decorated_definition":
        p = p.parent
    return p is not None and p.type == "block" and _parent_type(p) == "class_definition"


def _is_cpp_method(node):
    return _parent_type(node) == "field_declaration_list"


def _is_child_of(*parents):
    def pred(node):
        return _parent_type(node) in parents and node.type != "comment"
    return pred


def _any_named(node):
    return node.type != "comment"


def _js_is_const(node):
    first = node.child(0)
    return first is not None and first.type == "const"


def _cpp_is_variable(node):
    for c in node.children_by_field_name("declarator"):
        if c.type in ("function_declarator",):
            return False
    return True


def _cpp_is_const(node):
    return _cpp_is_variable(node) and any(
        c.type == "type_qualifier" and c.text == b"const" for c in node.children
    )


def _is_statement_type(node):
    return node.type.endswith("_statement")


_NONE = {"python": (frozenset(), None), "javascript": (frozenset(), None), "cpp": (frozenset(), None)}

SELECTORS = {
    "program": _types(_ROOTS),
    "module": _types(_ROOTS),
    "namespace": _types({"python": set(), "javascript": set(), "cpp": {"namespace_definition"}}),
    "import": _types({
        "python": {"import_statement", "import_from_statement", "future_import_statement"},
        "javascript": {"import_statement"},
        "cpp": {"preproc_include", "using_declaration"},
    }),
    "export": _types({"python": set(), "javascript": {"export_statement"}, "cpp": set()}),
    "declaration": _types({
        "python": {"function_definition", "class_definition"},
        "javascript": {"lexical_declaration", "variable_declaration", "function_declaration",
                       "generator_function_declaration", "class_declaration"},
        "cpp": {"declaration", "function_definition", "type_definition", "alias_declaration",
                "field_declaration"},
    }),
    "definition": _types({
        "python": {"function_definition", "class_definition"},
        "javascript": {"function_declaration", "generator_function_declaration",
                       "class_declaration", "method_definition"},
        "cpp": {"function_definition", "namespace_definition"},
    }),
    "variable_declaration": {
        "python": (frozenset(), None),
        "javascript": (frozenset({"lexical_declaration", "variable_declaration"}), None),
        "cpp": (frozenset({"declaration"}), _cpp_is_variable),
    },
    "constant_declaration": {
        "python": (frozenset(), None),
        "javascript": (frozenset({"lexical_declaration"}), _js_is_const),
        "cpp": (frozenset({"declaration"}), _cpp_is_const),
    },
    "type_declaration": _types({
        "python": {"type_alias_statement"},
        "javascript": set(),
        "cpp": {"type_definition", "alias_declaration"},
    }),
    "function_declaration": _types({
        "python": {"function_definition"},
        "javascript": {"function_declaration", "generator_function_declaration"},
        "cpp": {"function_definition"},
    }),
    "method_declaration": {
        "python": (frozenset({"function_definition"}), _is_py_method_any),
        "javascript": (frozenset({"method_definition"}), None),
        "cpp": (frozenset({"function_definition"}), _is_cpp_method),
    },
    "class_declaration": _types({
        "python": {"class_definition"},
        "javascript": {"class_declaration"},
        "cpp": {"class_specifier"},
    }),
    "interface_declaration": _NONE,
    "struct_declaration": _types({"python": set(), "javascript": set(), "cpp": {"struct_specifier"}}),
    "enum_declaration": _types({"python": set(), "javascript": set(), "cpp": {"enum_specifier"}}),
    "field_declaration": _types({
        "python": set(),
        "javascript": {"field_definition"},
        "cpp": {"field_declaration"},
    }),
    "type": _types({
        "python": {"type"},
        "javascript": set(),
        "cpp": {"primitive_type", "type_identifier", "sized_type_specifier", "template_type",
                "qualified_identifier_type"},
    }),
    "generic_type": _types({"python": {"generic_type"}, "javascript": set(), "cpp": {"template_type"}}),
    "parameter": {
        "python": (None, _is_child_of("parameters", "lambda_parameters")),
        "javascript": (None, _is_child_of("formal_parameters")),
        "cpp": (frozenset({"parameter_declaration", "optional_parameter_declaration",
                           "variadic_parameter_declaration"}), None),
    },
    "argument": {
        "python": (None, _is_child_of("argument_list")),
        "javascript": (None, _is_child_of("arguments")),
        "cpp": (None, _is_child_of("argument_list")),
    },
    "block": _types({"python": {"block"}, "javascript": {"statement_block"},
                     "cpp": {"compound_statement"}}),
    "statement": {lang: (None, _is_statement_type) for lang in ("python", "javascript", "cpp")},
    "return_statement": _types({l: {"return_statement"} for l in ("python", "javascript", "cpp")}),
    "throw_statement": _types({"python": {"raise_statement"}, "javascript": {"throw_statement"},
                               "cpp": {"throw_statement"}}),
    "break_statement": _types({l: {"break_statement"} for l in ("python", "javascript", "cpp")}),
    "continue_statement": _types({l: {"continue_statement"} for l in ("python", "javascript", "cpp")}),
    "if_statement": _types({l: {"if_statement"} for l in ("python", "javascript", "cpp")}),
    "else_clause": _types({l: {"else_clause"} for l in ("python", "javascript", "cpp")}),
    "switch_statement": _types({"python": {"match_statement"}, "javascript": {"switch_statement"},
                                "cpp": {"switch_statement"}}),
    "case_clause": _types({"python": {"case_clause"},
                           "javascript": {"switch_case", "switch_default"},
                           "cpp": {"case_statement"}}),
    "for_statement": _types({"python": {"for_statement"},
                             "javascript": {"for_statement", "for_in_statement"},
                             "cpp": {"for_statement", "for_range_loop"}}),
    "while_statement": _types({l: {"while_statement"} for l in ("python", "javascript", "cpp")}),
    "do_while_statement": _types({"python": set(), "javascript": {"do_statement"},
                                  "cpp": {"do_statement"}}),
    "try_statement": _types({l: {"try_statement"} for l in ("python", "javascript", "cpp")}),
    "catch_clause": _types({"python": {"except_clause", "except_group_clause"},
                            "javascript": {"catch_clause"}, "cpp": {"catch_clause"}}),
    "finally_clause": _types({"python": {"finally_clause"}, "javascript": {"finally_clause"},
                              "cpp": set()}),
    "expression": _types(_EXPRESSION),
    "assignment_expression": _types(_ASSIGN),
    "call_expression": _types(_CALL),
    "member_expression": _types(_MEMBER),
    "subscript_expression": _types(_SUBSCRIPT),
    "binary_expression": _types(_BINARY),
    "unary_expression": _types(_UNARY),
    "conditional_expression": _types(_CONDITIONAL),
    "literal": _types(_LITERAL),
    "string_literal": _types(_STRING),
    "numeric_literal": _types(_NUMERIC),
    "boolean_literal": _types(_BOOLEAN),
    "null_literal": _types(_NULL),
    "array_literal": _types(_ARRAY),
    "object_literal": _types(_OBJECT),
    "annotation": _types({"python": {"type"}, "javascript": set(), "cpp": set()}),
    "decorator": _types({"python": {"decorator"}, "javascript": {"decorator"}, "cpp": set()}),
    "attribute": _types({"python": set(), "javascript": set(), "cpp": {"attribute_declaration"}}),
    "access_modifier": _types({"python": set(), "javascript": {"accessibility_modifier"},
                               "cpp": {"access_specifier"}}),
    "operator": "operator",
    "identifier": _types(_IDENTIFIER),
    "comment": _types({l: {"comment"} for l in ("python", "javascript", "cpp")}),
}

ALLOWED_SELECTORS = frozenset(SELECTORS)
_OPERATOR_FIELDS = ("operator", "operators")


def _iter_nodes(root):
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


def find_selector_matches(selector, lang, tree):
    """Yield (start_byte, end_byte) of nodes matching the abstract selector."""
    spec = SELECTORS[selector]
    seen = set()
    if spec == "operator":
        for node in _iter_nodes(tree.root_node):
            for i, child in enumerate(node.children):
                if child.end_byte > child.start_byte and \
                        node.field_name_for_child(i) in _OPERATOR_FIELDS:
                    key = (child.start_byte, child.end_byte)
                    if key not in seen:
                        seen.add(key)
                        yield key
        return
    types, pred = spec[lang]
    if types is not None and not types:
        return
    for node in _iter_nodes(tree.root_node):
        if not node.is_named or node.end_byte <= node.start_byte:
            continue
        if node.type == "ERROR" or node.is_missing:
            continue
        if types is not None and node.type not in types:
            continue
        if pred is not None and not pred(node):
            continue
        end = node.end_byte
        if node.type.startswith("preproc_"):
            # Preprocessor directives include their terminating newline.
            end = node.start_byte + len(node.text.rstrip())
        key = (node.start_byte, end)
        if key not in seen:
            seen.add(key)
            yield key


# ---------------------------------------------------------------------------
# Rust, Java, Go and Haskell
# ---------------------------------------------------------------------------

def _rust_is_method(node):
    p = node.parent
    return p is not None and p.type == "declaration_list" and _parent_type(p) in (
        "impl_item", "trait_item")


def _rust_is_statement(node):
    return node.type in ("expression_statement", "let_declaration", "empty_statement")


def _java_is_statement(node):
    return node.type.endswith("_statement") or node.type in (
        "local_variable_declaration", "block")


def _java_is_const(node):
    if node.type == "constant_declaration":
        return True
    for c in node.children:
        if c.type == "modifiers":
            words = {m.type for m in c.children}
            return "final" in words
    return False


def _go_is_statement(node):
    return node.type.endswith("_statement") or node.type in (
        "short_var_declaration", "var_declaration", "const_declaration")


def _go_is_struct(node):
    t = node.child_by_field_name("type")
    return t is not None and t.type == "struct_type"


def _go_is_interface(node):
    t = node.child_by_field_name("type")
    return t is not None and t.type == "interface_type"


_NEW = {
    "rust": {
        "program": {"source_file"}, "module": {"source_file"},
        "namespace": {"mod_item"},
        "import": {"use_declaration", "extern_crate_declaration"},
        "export": set(),
        "declaration": {"function_item", "struct_item", "enum_item", "trait_item", "impl_item",
                        "type_item", "const_item", "static_item", "let_declaration",
                        "mod_item", "union_item", "macro_definition"},
        "definition": {"function_item", "struct_item", "enum_item", "trait_item", "impl_item",
                       "mod_item", "union_item", "macro_definition"},
        "variable_declaration": {"let_declaration", "static_item"},
        "constant_declaration": {"const_item"},
        "type_declaration": {"type_item"},
        "function_declaration": {"function_item"},
        "method_declaration": ({"function_item", "function_signature_item"}, _rust_is_method),
        "class_declaration": set(),
        "interface_declaration": {"trait_item"},
        "struct_declaration": {"struct_item"},
        "enum_declaration": {"enum_item"},
        "field_declaration": {"field_declaration"},
        "type": {"primitive_type", "type_identifier", "generic_type", "reference_type",
                 "pointer_type", "array_type", "tuple_type", "scoped_type_identifier",
                 "unit_type", "function_type", "dynamic_type", "abstract_type"},
        "generic_type": {"generic_type"},
        "parameter": {"parameter", "self_parameter", "variadic_parameter"},
        "argument": (None, _is_child_of("arguments")),
        "block": {"block"},
        "statement": (None, _rust_is_statement),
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
        "do_while_statement": set(),
        "try_statement": set(),
        "catch_clause": set(),
        "finally_clause": set(),
        "call_expression": {"call_expression", "macro_invocation"},
        "member_expression": {"field_expression"},
        "subscript_expression": {"index_expression"},
        "binary_expression": {"binary_expression"},
        "unary_expression": {"unary_expression", "reference_expression"},
        "conditional_expression": set(),
        "assignment_expression": {"assignment_expression", "compound_assignment_expr"},
        "string_literal": {"string_literal", "raw_string_literal", "char_literal"},
        "numeric_literal": {"integer_literal", "float_literal"},
        "boolean_literal": {"boolean_literal"},
        "null_literal": set(),
        "array_literal": {"array_expression"},
        "object_literal": {"struct_expression"},
        "annotation": set(),
        "decorator": set(),
        "attribute": {"attribute_item", "inner_attribute_item"},
        "access_modifier": {"visibility_modifier"},
        "identifier": {"identifier", "field_identifier", "type_identifier",
                       "shorthand_field_identifier"},
        "comment": {"line_comment", "block_comment"},
        "_literal_extra": {"tuple_expression", "unit_expression", "negative_literal"},
        "_expression_extra": {"closure_expression", "await_expression", "parenthesized_expression",
                              "try_expression", "type_cast_expression", "range_expression",
                              "if_expression", "match_expression", "block", "return_expression",
                              "break_expression", "continue_expression", "loop_expression",
                              "while_expression", "for_expression", "scoped_identifier"},
    },
    "java": {
        "program": {"program"}, "module": {"program"},
        "namespace": {"package_declaration"},
        "import": {"import_declaration"},
        "export": set(),
        "declaration": {"class_declaration", "interface_declaration", "enum_declaration",
                        "record_declaration", "annotation_type_declaration",
                        "method_declaration", "constructor_declaration", "field_declaration",
                        "local_variable_declaration", "constant_declaration"},
        "definition": {"class_declaration", "interface_declaration", "enum_declaration",
                       "record_declaration", "annotation_type_declaration",
                       "method_declaration", "constructor_declaration"},
        "variable_declaration": {"local_variable_declaration", "field_declaration"},
        "constant_declaration": ({"local_variable_declaration", "field_declaration",
                                  "constant_declaration"}, _java_is_const),
        "type_declaration": {"class_declaration", "interface_declaration", "enum_declaration",
                             "record_declaration", "annotation_type_declaration"},
        "function_declaration": {"method_declaration", "constructor_declaration"},
        "method_declaration": {"method_declaration", "constructor_declaration"},
        "class_declaration": {"class_declaration", "record_declaration"},
        "interface_declaration": {"interface_declaration", "annotation_type_declaration"},
        "struct_declaration": {"record_declaration"},
        "enum_declaration": {"enum_declaration"},
        "field_declaration": {"field_declaration", "constant_declaration"},
        "type": {"integral_type", "floating_point_type", "boolean_type", "void_type",
                 "type_identifier", "generic_type", "array_type", "scoped_type_identifier"},
        "generic_type": {"generic_type"},
        "parameter": {"formal_parameter", "spread_parameter", "receiver_parameter",
                      "catch_formal_parameter"},
        "argument": (None, _is_child_of("argument_list")),
        "block": {"block", "constructor_body"},
        "statement": (None, _java_is_statement),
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
        "call_expression": {"method_invocation", "object_creation_expression"},
        "member_expression": {"field_access"},
        "subscript_expression": {"array_access"},
        "binary_expression": {"binary_expression", "instanceof_expression"},
        "unary_expression": {"unary_expression", "update_expression"},
        "conditional_expression": {"ternary_expression"},
        "assignment_expression": {"assignment_expression"},
        "string_literal": {"string_literal", "character_literal"},
        "numeric_literal": {"decimal_integer_literal", "hex_integer_literal",
                            "octal_integer_literal", "binary_integer_literal",
                            "decimal_floating_point_literal", "hex_floating_point_literal"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"null_literal"},
        "array_literal": {"array_initializer"},
        "object_literal": set(),
        "annotation": {"annotation", "marker_annotation"},
        "decorator": {"annotation", "marker_annotation"},
        "attribute": set(),
        "access_modifier": {"modifiers"},
        "identifier": {"identifier", "type_identifier"},
        "comment": {"line_comment", "block_comment"},
        "_literal_extra": {"class_literal"},
        "_expression_extra": {"lambda_expression", "cast_expression", "parenthesized_expression",
                              "array_creation_expression", "method_reference",
                              "switch_expression", "this"},
    },
    "go": {
        "program": {"source_file"}, "module": {"source_file"},
        "namespace": {"package_clause"},
        "import": {"import_declaration"},
        "export": set(),
        "declaration": {"function_declaration", "method_declaration", "var_declaration",
                        "const_declaration", "type_declaration", "short_var_declaration"},
        "definition": {"function_declaration", "method_declaration", "type_declaration"},
        "variable_declaration": {"var_declaration", "short_var_declaration"},
        "constant_declaration": {"const_declaration"},
        "type_declaration": {"type_declaration"},
        "function_declaration": {"function_declaration"},
        "method_declaration": {"method_declaration"},
        "class_declaration": set(),
        "interface_declaration": ({"type_spec"}, _go_is_interface),
        "struct_declaration": ({"type_spec"}, _go_is_struct),
        "enum_declaration": set(),
        "field_declaration": {"field_declaration"},
        "type": {"type_identifier", "qualified_type", "pointer_type", "slice_type", "array_type",
                 "map_type", "channel_type", "function_type", "struct_type", "interface_type",
                 "generic_type"},
        "generic_type": {"generic_type"},
        "parameter": {"parameter_declaration", "variadic_parameter_declaration"},
        "argument": (None, _is_child_of("argument_list")),
        "block": {"block"},
        "statement": (None, _go_is_statement),
        "return_statement": {"return_statement"},
        "throw_statement": set(),
        "break_statement": {"break_statement"},
        "continue_statement": {"continue_statement"},
        "if_statement": {"if_statement"},
        "else_clause": set(),
        "switch_statement": {"expression_switch_statement", "type_switch_statement",
                             "select_statement"},
        "case_clause": {"expression_case", "default_case", "type_case", "communication_case"},
        "for_statement": {"for_statement"},
        "while_statement": set(),
        "do_while_statement": set(),
        "try_statement": set(),
        "catch_clause": set(),
        "finally_clause": set(),
        "call_expression": {"call_expression"},
        "member_expression": {"selector_expression"},
        "subscript_expression": {"index_expression", "slice_expression"},
        "binary_expression": {"binary_expression"},
        "unary_expression": {"unary_expression"},
        "conditional_expression": set(),
        "assignment_expression": {"assignment_statement", "short_var_declaration"},
        "string_literal": {"interpreted_string_literal", "raw_string_literal", "rune_literal"},
        "numeric_literal": {"int_literal", "float_literal", "imaginary_literal"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"nil"},
        "array_literal": set(),
        "object_literal": {"composite_literal"},
        "annotation": set(),
        "decorator": set(),
        "attribute": set(),
        "access_modifier": set(),
        "identifier": {"identifier", "field_identifier", "type_identifier",
                       "package_identifier"},
        "comment": {"comment"},
        "_literal_extra": set(),
        "_expression_extra": {"func_literal", "parenthesized_expression",
                              "type_assertion_expression", "type_conversion_expression",
                              "type_instantiation_expression"},
    },
    "haskell": {
        "program": {"haskell"}, "module": {"haskell"},
        "namespace": {"header"},
        "import": {"import"},
        "export": {"exports"},
        "declaration": {"function", "bind", "signature", "data_type", "newtype", "type_synonym",
                        "class", "instance", "type_family", "data_family"},
        "definition": {"function", "bind", "data_type", "newtype", "class", "instance"},
        "variable_declaration": {"bind"},
        "constant_declaration": set(),
        "type_declaration": {"data_type", "newtype", "type_synonym", "type_family",
                             "data_family"},
        "function_declaration": {"function"},
        "method_declaration": set(),
        "class_declaration": {"class"},
        "interface_declaration": {"class"},
        "struct_declaration": set(),
        "enum_declaration": set(),
        "field_declaration": {"field"},
        "type": set(),
        "generic_type": set(),
        "parameter": (None, _is_child_of("patterns")),
        "argument": set(),
        "block": set(),
        "statement": set(),
        "return_statement": set(),
        "throw_statement": set(),
        "break_statement": set(),
        "continue_statement": set(),
        "if_statement": {"conditional"},
        "else_clause": set(),
        "switch_statement": {"case"},
        "case_clause": {"alternative"},
        "for_statement": set(),
        "while_statement": set(),
        "do_while_statement": set(),
        "try_statement": set(),
        "catch_clause": set(),
        "finally_clause": set(),
        "call_expression": {"apply"},
        "member_expression": {"projection"},
        "subscript_expression": set(),
        "binary_expression": {"infix"},
        "unary_expression": {"negation"},
        "conditional_expression": {"conditional"},
        "assignment_expression": set(),
        "string_literal": {"string", "char"},
        "numeric_literal": {"integer", "float"},
        "boolean_literal": set(),
        "null_literal": set(),
        "array_literal": {"list"},
        "object_literal": {"record"},
        "annotation": {"signature"},
        "decorator": set(),
        "attribute": {"pragma"},
        "access_modifier": set(),
        "identifier": {"variable", "name", "constructor"},
        "comment": {"comment", "haddock"},
        "_literal_extra": {"tuple", "unit", "empty_list"},
        "_expression_extra": {"lambda", "let_in", "do", "parens", "list_comprehension",
                              "left_section", "right_section", "case", "conditional"},
    },
}


def _entry(value):
    if isinstance(value, tuple):
        types, pred = value
        return (frozenset(types) if types is not None else None, pred)
    return (frozenset(value), None)


def _install_new_languages():
    for lang, table in _NEW.items():
        def ts(*names):
            out = set()
            for n in names:
                v = table[n]
                out |= v if isinstance(v, set) else set(v[0] or ())
            return out
        literal = ts("string_literal", "numeric_literal", "boolean_literal", "null_literal",
                     "array_literal", "object_literal", "_literal_extra")
        expression = literal | ts("call_expression", "member_expression",
                                  "subscript_expression", "binary_expression",
                                  "unary_expression", "conditional_expression",
                                  "assignment_expression", "_expression_extra")
        for name, spec in SELECTORS.items():
            if spec == "operator":
                continue
            if name == "literal":
                spec[lang] = (frozenset(literal), None)
            elif name == "expression":
                spec[lang] = (frozenset(expression), None)
            else:
                spec[lang] = _entry(table[name])


_install_new_languages()
