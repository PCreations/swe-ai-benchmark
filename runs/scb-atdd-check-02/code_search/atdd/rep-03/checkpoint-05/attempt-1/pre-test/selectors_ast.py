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
