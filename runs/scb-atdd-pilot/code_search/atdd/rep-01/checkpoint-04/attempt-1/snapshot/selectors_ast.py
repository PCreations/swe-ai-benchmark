"""Selector rules (kind: "selector"): match AST nodes by a generic node type.

Each generic selector name maps, per language, to a set of tree-sitter node
types and/or a predicate over (node, field_name, parent). Selectors are
language-neutral; a selector without a counterpart in a language simply never
matches there.
"""

SELECTOR_NAMES = [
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
SELECTORS = set(SELECTOR_NAMES)

# ---------------------------------------------------------------- type tables

_PY = {
    "program": {"module"},
    "module": {"module"},
    "import": {"import_statement", "import_from_statement", "future_import_statement"},
    "function_declaration": {"function_definition"},
    "class_declaration": {"class_definition"},
    "definition": {"function_definition", "class_definition", "decorated_definition"},
    "variable_declaration": {"assignment", "augmented_assignment"},
    "type_declaration": {"type_alias_statement"},
    "type": {"type"},
    "generic_type": {"generic_type"},
    "block": {"block"},
    "return_statement": {"return_statement"},
    "throw_statement": {"raise_statement"},
    "break_statement": {"break_statement"},
    "continue_statement": {"continue_statement"},
    "if_statement": {"if_statement"},
    "else_clause": {"else_clause", "elif_clause"},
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
    "array_literal": {"list", "tuple"},
    "object_literal": {"dictionary", "set"},
    "decorator": {"decorator"},
    "annotation": {"decorator"},
    "identifier": {"identifier"},
    "comment": {"comment"},
    "_statement_extra": {"expression_statement", "pass_statement", "global_statement",
                         "nonlocal_statement", "assert_statement", "delete_statement",
                         "with_statement", "print_statement", "exec_statement"},
    "_expression_extra": {"lambda", "await", "list_comprehension", "dictionary_comprehension",
                          "set_comprehension", "generator_expression", "parenthesized_expression",
                          "yield"},
    "_param_parents": {"parameters", "lambda_parameters"},
    "_arg_parents": {"argument_list"},
    "_operator_parents": {"binary_operator", "boolean_operator", "comparison_operator",
                          "unary_operator", "not_operator", "augmented_assignment",
                          "assignment"},
}

_JS = {
    "program": {"program"},
    "module": {"program"},
    "import": {"import_statement"},
    "export": {"export_statement"},
    "declaration": {"variable_declaration", "lexical_declaration", "function_declaration",
                    "generator_function_declaration", "class_declaration"},
    "definition": {"function_declaration", "generator_function_declaration",
                   "class_declaration", "method_definition"},
    "variable_declaration": {"variable_declaration", "lexical_declaration"},
    "function_declaration": {"function_declaration", "generator_function_declaration"},
    "method_declaration": {"method_definition"},
    "class_declaration": {"class_declaration"},
    "field_declaration": {"field_definition"},
    "block": {"statement_block", "class_body"},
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
    "identifier": {"identifier", "property_identifier", "shorthand_property_identifier",
                   "private_property_identifier"},
    "comment": {"comment"},
    "_literal_extra": {"regex"},
    "_statement_extra": {"expression_statement", "empty_statement", "labeled_statement",
                         "debugger_statement", "with_statement", "statement_block",
                         "variable_declaration", "lexical_declaration",
                         "function_declaration", "class_declaration", "import_statement",
                         "export_statement", "generator_function_declaration"},
    "_expression_extra": {"arrow_function", "function_expression", "class", "await_expression",
                          "yield_expression", "parenthesized_expression", "sequence_expression",
                          "spread_element", "this", "super"},
    "_param_parents": {"formal_parameters"},
    "_arg_parents": {"arguments"},
    "_operator_parents": {"binary_expression", "unary_expression", "update_expression",
                          "augmented_assignment_expression"},
}

_CPP = {
    "program": {"translation_unit"},
    "module": {"translation_unit"},
    "namespace": {"namespace_definition"},
    "import": {"preproc_include", "using_declaration"},
    "declaration": {"declaration", "field_declaration", "alias_declaration", "type_definition",
                    "template_declaration", "using_declaration"},
    "definition": {"function_definition", "namespace_definition"},
    "type_declaration": {"alias_declaration", "type_definition"},
    "class_declaration": {"class_specifier"},
    "struct_declaration": {"struct_specifier", "union_specifier"},
    "enum_declaration": {"enum_specifier"},
    "field_declaration": {"field_declaration"},
    "type": {"primitive_type", "type_identifier", "sized_type_specifier", "template_type",
             "type_descriptor", "auto", "placeholder_type_specifier"},
    "generic_type": {"template_type"},
    "parameter": {"parameter_declaration", "optional_parameter_declaration",
                  "variadic_parameter_declaration"},
    "block": {"compound_statement", "field_declaration_list", "declaration_list"},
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
    "assignment_expression": {"assignment_expression"},
    "call_expression": {"call_expression"},
    "member_expression": {"field_expression"},
    "subscript_expression": {"subscript_expression"},
    "binary_expression": {"binary_expression"},
    "unary_expression": {"unary_expression", "pointer_expression", "update_expression"},
    "conditional_expression": {"conditional_expression"},
    "string_literal": {"string_literal", "raw_string_literal", "concatenated_string",
                       "char_literal"},
    "numeric_literal": {"number_literal"},
    "boolean_literal": {"true", "false"},
    "null_literal": {"null", "nullptr"},
    "array_literal": {"initializer_list"},
    "object_literal": set(),
    "attribute": {"attribute_declaration", "attribute"},
    "annotation": {"attribute_declaration"},
    "access_modifier": {"access_specifier"},
    "identifier": {"identifier", "field_identifier", "namespace_identifier"},
    "comment": {"comment"},
    "_statement_extra": {"expression_statement", "labeled_statement", "goto_statement",
                         "compound_statement", "declaration"},
    "_expression_extra": {"parenthesized_expression", "cast_expression", "sizeof_expression",
                          "new_expression", "delete_expression", "lambda_expression",
                          "comma_expression", "this", "qualified_identifier"},
    "_param_parents": {"parameter_list"},
    "_arg_parents": {"argument_list"},
    "_operator_parents": {"binary_expression", "unary_expression", "pointer_expression",
                          "update_expression", "assignment_expression"},
}

TABLES = {"python": _PY, "javascript": _JS, "cpp": _CPP}

_LITERAL_PARTS = ("string_literal", "numeric_literal", "boolean_literal", "null_literal",
                  "array_literal", "object_literal")
_EXPR_PARTS = ("assignment_expression", "call_expression", "member_expression",
               "subscript_expression", "binary_expression", "unary_expression",
               "conditional_expression", "identifier") + _LITERAL_PARTS


def _types(lang, name):
    return TABLES[lang].get(name, set())


def _js_lexical_kind(node):
    first = node.children[0] if node.children else None
    return first.type if first is not None else None


def _cpp_has_function_declarator(node):
    for child in node.children_by_field_name("declarator"):
        n = child
        while n is not None and n.type in ("pointer_declarator", "reference_declarator"):
            n = n.child_by_field_name("declarator")
        if n is not None and n.type == "function_declarator":
            return True
    return False


def _cpp_is_method(node, parent):
    if node.type == "function_definition":
        if parent is not None and parent.type == "field_declaration_list":
            return True
        decl = node.child_by_field_name("declarator")
        while decl is not None and decl.type in ("pointer_declarator", "reference_declarator"):
            decl = decl.child_by_field_name("declarator")
        if decl is not None and decl.type == "function_declarator":
            inner = decl.child_by_field_name("declarator")
            return inner is not None and inner.type == "qualified_identifier"
        return False
    if node.type == "field_declaration":
        return _cpp_has_function_declarator(node)
    return False


def _py_in_class(parent):
    return parent is not None and parent.type == "block" and \
        parent.parent is not None and parent.parent.type == "class_definition"


def matches(lang, name, node, field, parent):
    """Return True when ``node`` is an instance of generic selector ``name``."""
    t = node.type
    table = TABLES[lang]
    if name == "operator":
        return (not node.is_named and field == "operator") or \
            (lang == "cpp" and t == "operator_name") or \
            (not node.is_named and parent is not None and t != "," and
             parent.type in table["_operator_parents"] and field == "operator")
    if not node.is_named:
        return False
    if name == "literal":
        return any(t in _types(lang, p) for p in _LITERAL_PARTS) or \
            t in table.get("_literal_extra", set())
    if name == "expression":
        return any(t in _types(lang, p) for p in _EXPR_PARTS) or \
            t in table.get("_expression_extra", set())
    if name == "statement":
        return t.endswith("_statement") or t in table.get("_statement_extra", set())
    if name in ("parameter", "argument"):
        if t == "comment":
            return False
        if t in _types(lang, name):
            return True
        key = "_param_parents" if name == "parameter" else "_arg_parents"
        return parent is not None and parent.type in table[key] and \
            not (lang == "cpp" and name == "parameter")
    # Language-specific refinements.
    if lang == "javascript":
        if t == "lexical_declaration" and name in ("variable_declaration", "constant_declaration"):
            is_const = _js_lexical_kind(node) == "const"
            return is_const if name == "constant_declaration" else not is_const
        if name == "method_declaration" and t == "method_definition":
            return True
        if name == "function_declaration" and t in ("function_expression", "arrow_function"):
            return False
    if lang == "cpp":
        if name == "function_declaration":
            return t == "function_definition" and not _cpp_is_method(node, parent) or \
                (t == "declaration" and _cpp_has_function_declarator(node))
        if name == "method_declaration":
            return _cpp_is_method(node, parent)
        if name == "variable_declaration":
            return t == "declaration" and not _cpp_has_function_declarator(node)
        if name == "constant_declaration":
            return t == "declaration" and not _cpp_has_function_declarator(node) and any(
                c.type == "type_qualifier" and c.text in (b"const", b"constexpr")
                for c in node.children
            )
        if name == "type_declaration" and t in ("class_specifier", "struct_specifier",
                                                "enum_specifier", "union_specifier"):
            return node.child_by_field_name("body") is not None
        if name in ("class_declaration", "struct_declaration", "enum_declaration") and \
                t in _types(lang, name):
            return node.child_by_field_name("body") is not None
    if lang == "python":
        if name == "method_declaration":
            return t == "function_definition" and _py_in_class(parent)
        if name == "function_declaration" and t == "function_definition":
            return True
    return t in _types(lang, name)


def find(lang, name, root):
    """Yield every node in the tree (pre-order) matching selector ``name``."""
    cursor = root.walk()
    parents = []
    while True:
        node = cursor.node
        if matches(lang, name, node, cursor.field_name, parents[-1] if parents else None):
            yield node
        if cursor.goto_first_child():
            parents.append(node)
            continue
        while not cursor.goto_next_sibling():
            if not cursor.goto_parent():
                return
            parents.pop()
