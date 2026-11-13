"""Mapping of generic selector node types to tree-sitter node types per language."""

import selectors_ext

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

COMMENTS = {"comment", "line_comment", "block_comment"}


def _parent(n):
    return n.parent


def _field_of(node):
    p = node.parent
    if p is None:
        return None
    for i, c in enumerate(p.children):
        if c == node:
            return p.field_name_for_child(i)
    return None


# ---------------------------------------------------------------- simple maps
SIMPLE = {
    "python": {
        "program": {"module"},
        "module": {"module"},
        "namespace": set(),
        "import": {"import_statement", "import_from_statement", "future_import_statement"},
        "export": set(),
        "type_declaration": {"type_alias_statement"},
        "class_declaration": {"class_definition"},
        "interface_declaration": set(),
        "struct_declaration": set(),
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
        "do_while_statement": set(),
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
        "annotation": {"decorator"},
        "decorator": {"decorator"},
        "attribute": set(),
        "access_modifier": set(),
        "identifier": {"identifier"},
        "comment": COMMENTS,
    },
    "javascript": {
        "program": {"program"},
        "module": {"program"},
        "namespace": set(),
        "import": {"import_statement"},
        "export": {"export_statement"},
        "type_declaration": set(),
        "function_declaration": {"function_declaration", "generator_function_declaration"},
        "method_declaration": {"method_definition"},
        "class_declaration": {"class_declaration"},
        "interface_declaration": set(),
        "struct_declaration": set(),
        "enum_declaration": set(),
        "field_declaration": {"field_definition"},
        "type": set(),
        "generic_type": set(),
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
        "null_literal": {"null", "undefined"},
        "array_literal": {"array"},
        "object_literal": {"object"},
        "annotation": {"decorator"},
        "decorator": {"decorator"},
        "attribute": set(),
        "access_modifier": set(),
        "identifier": {"identifier", "property_identifier", "shorthand_property_identifier",
                       "private_property_identifier", "shorthand_property_identifier_pattern"},
        "comment": COMMENTS,
    },
    "cpp": {
        "program": {"translation_unit"},
        "module": {"translation_unit"},
        "namespace": {"namespace_definition"},
        "import": {"preproc_include", "using_declaration"},
        "export": set(),
        "type_declaration": {"type_definition", "alias_declaration"},
        "interface_declaration": set(),
        "field_declaration": {"field_declaration"},
        "type": {"primitive_type", "type_identifier", "template_type", "sized_type_specifier",
                 "placeholder_type_specifier", "type_descriptor"},
        "generic_type": {"template_type"},
        "block": {"compound_statement"},
        "return_statement": {"return_statement"},
        "throw_statement": {"throw_statement", "throw_expression"},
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
        "string_literal": {"string_literal", "raw_string_literal", "concatenated_string"},
        "numeric_literal": {"number_literal"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"null", "nullptr"},
        "array_literal": {"initializer_list"},
        "object_literal": set(),
        "annotation": {"attribute_declaration"},
        "decorator": set(),
        "attribute": {"attribute_declaration"},
        "access_modifier": {"access_specifier"},
        "identifier": {"identifier", "field_identifier", "namespace_identifier"},
        "comment": COMMENTS,
    },
}

EXTRA_LITERALS = {
    "python": {"set", "tuple"},
    "javascript": {"regex"},
    "cpp": {"char_literal"},
}

EXPRESSIONS = {
    "python": {"call", "attribute", "subscript", "binary_operator", "boolean_operator",
               "comparison_operator", "unary_operator", "not_operator",
               "conditional_expression", "lambda", "named_expression", "await",
               "list_comprehension", "dictionary_comprehension", "set_comprehension",
               "generator_expression", "parenthesized_expression", "assignment",
               "augmented_assignment"},
    "javascript": {"call_expression", "member_expression", "subscript_expression",
                   "binary_expression", "unary_expression", "update_expression",
                   "ternary_expression", "assignment_expression",
                   "augmented_assignment_expression", "new_expression", "arrow_function",
                   "function_expression", "await_expression", "yield_expression",
                   "parenthesized_expression", "sequence_expression", "spread_element"},
    "cpp": {"call_expression", "field_expression", "subscript_expression",
            "binary_expression", "unary_expression", "update_expression",
            "pointer_expression", "conditional_expression", "assignment_expression",
            "cast_expression", "sizeof_expression", "new_expression", "delete_expression",
            "lambda_expression", "parenthesized_expression", "comma_expression",
            "throw_expression"},
}

PY_FUNC_PARENT = {"block"}


# ---------------------------------------------------------------- predicates
def _py_in_class_body(node):
    p = node.parent
    if p is not None and p.type == "decorated_definition":
        p = p.parent
    return p is not None and p.type == "block" and p.parent is not None \
        and p.parent.type == "class_definition"


def _py_assign_stmt(node):
    """Assignment that forms a statement (child of expression_statement)."""
    return node.type == "assignment" and node.parent is not None \
        and node.parent.type == "expression_statement"


def _py_is_const(node):
    left = node.child_by_field_name("left")
    if left is None or left.type != "identifier":
        return False
    name = left.text.decode("utf-8", "replace")
    return name.upper() == name and any(c.isalpha() for c in name)


def _cpp_has_body(node):
    return node.child_by_field_name("body") is not None


def _cpp_decl_is_function(node):
    d = node.child_by_field_name("declarator")
    while d is not None and d.type in ("pointer_declarator", "reference_declarator"):
        d = d.child_by_field_name("declarator")
    return d is not None and d.type == "function_declarator"


def _cpp_is_const(node):
    for c in node.children:
        if c.type == "type_qualifier" and c.text in (b"const", b"constexpr"):
            return True
        if c.type in ("constexpr",) or (not c.is_named and c.type == "constexpr"):
            return True
    return False


def _cpp_in_class(node):
    p = node.parent
    if p is not None and p.type == "template_declaration":
        p = p.parent
    return p is not None and p.type == "field_declaration_list"


def _cpp_qualified_def(node):
    d = node.child_by_field_name("declarator")
    while d is not None and d.type in ("pointer_declarator", "reference_declarator"):
        d = d.child_by_field_name("declarator")
    if d is None or d.type != "function_declarator":
        return False
    n = d.child_by_field_name("declarator")
    return n is not None and n.type == "qualified_identifier"


def _is_param(node, lang):
    p = node.parent
    if p is None or not node.is_named or node.type in COMMENTS:
        return False
    if lang == "python":
        return p.type in ("parameters", "lambda_parameters")
    if lang == "javascript":
        return p.type == "formal_parameters"
    return p.type in ("parameter_list",) and node.type in (
        "parameter_declaration", "optional_parameter_declaration",
        "variadic_parameter_declaration")


def _is_argument(node, lang):
    p = node.parent
    if p is None or not node.is_named or node.type in COMMENTS:
        return False
    if lang == "javascript":
        return p.type == "arguments"
    if p.type != "argument_list":
        return False
    if lang == "python":
        gp = p.parent
        return gp is not None and gp.type == "call"
    return True


def _is_operator(node, lang):
    if node.is_named and node.type != "operator_name":
        return False
    if node.type == "operator_name":
        return True
    p = node.parent
    if p is None:
        return False
    if p.type == "for_in_statement":
        return False
    f = _field_of(node)
    return f in ("operator", "operators")


def matches(selector, node, lang):
    if lang in selectors_ext.TABLES:
        return selectors_ext.matches(selector, node, lang)
    t = node.type
    if selector == "operator":
        return _is_operator(node, lang)
    if not node.is_named:
        return False
    simple = SIMPLE[lang]
    if selector in simple and selector not in ("type",):
        return t in simple[selector]
    if selector == "type":
        if t not in simple["type"]:
            return False
        if lang == "cpp" and t == "type_identifier":
            p = node.parent
            if p is not None and p.type in ("class_specifier", "struct_specifier",
                                            "enum_specifier", "union_specifier",
                                            "template_type", "type_definition",
                                            "alias_declaration"):
                f = _field_of(node)
                if f in ("name", "declarator"):
                    return False
        return True
    if selector == "literal":
        lits = set()
        for k in ("string_literal", "numeric_literal", "boolean_literal", "null_literal",
                  "array_literal", "object_literal"):
            lits |= simple[k]
        lits |= EXTRA_LITERALS[lang]
        return t in lits
    if selector == "expression":
        return t in EXPRESSIONS[lang]
    if selector == "parameter":
        return _is_param(node, lang)
    if selector == "argument":
        return _is_argument(node, lang)
    if selector == "operator":
        return _is_operator(node, lang)
    if lang == "python":
        if selector == "function_declaration":
            return t == "function_definition"
        if selector == "method_declaration":
            return t == "function_definition" and _py_in_class_body(node)
        if selector == "enum_declaration":
            if t != "class_definition":
                return False
            sup = node.child_by_field_name("superclasses")
            if sup is None:
                return False
            for c in sup.named_children:
                txt = c.text.decode("utf-8", "replace")
                if txt.split(".")[-1] in ("Enum", "IntEnum", "StrEnum", "Flag", "IntFlag"):
                    return True
            return False
        if selector == "field_declaration":
            return _py_assign_stmt(node) and node.parent.parent is not None \
                and _py_in_class_body(node.parent)
        if selector == "variable_declaration":
            return _py_assign_stmt(node)
        if selector == "constant_declaration":
            return _py_assign_stmt(node) and _py_is_const(node)
        if selector == "definition":
            return t in ("function_definition", "class_definition", "decorated_definition")
        if selector == "declaration":
            return t in ("function_definition", "class_definition", "type_alias_statement") \
                or _py_assign_stmt(node)
        if selector == "statement":
            return (t.endswith("_statement") or t in (
                "function_definition", "class_definition", "decorated_definition"))
    elif lang == "javascript":
        if selector == "variable_declaration":
            return t in ("lexical_declaration", "variable_declaration")
        if selector == "constant_declaration":
            return t == "lexical_declaration" and node.child(0) is not None \
                and node.child(0).type == "const"
        if selector == "definition":
            return t in ("function_declaration", "generator_function_declaration",
                         "class_declaration", "method_definition")
        if selector == "declaration":
            return t in ("function_declaration", "generator_function_declaration",
                         "class_declaration", "method_definition", "field_definition",
                         "lexical_declaration", "variable_declaration")
        if selector == "statement":
            return (t.endswith("_statement") or t in (
                "lexical_declaration", "variable_declaration", "function_declaration",
                "generator_function_declaration", "class_declaration"))
    else:
        if selector == "function_declaration":
            if t == "function_definition":
                return True
            return t in ("declaration", "field_declaration") and _cpp_decl_is_function(node)
        if selector == "method_declaration":
            if t == "function_definition":
                return _cpp_in_class(node) or _cpp_qualified_def(node)
            return t == "field_declaration" and _cpp_decl_is_function(node)
        if selector == "class_declaration":
            return t == "class_specifier" and _cpp_has_body(node)
        if selector == "struct_declaration":
            return t == "struct_specifier" and _cpp_has_body(node)
        if selector == "enum_declaration":
            return t == "enum_specifier" and _cpp_has_body(node)
        if selector == "variable_declaration":
            return t == "declaration" and not _cpp_decl_is_function(node)
        if selector == "constant_declaration":
            return t == "declaration" and not _cpp_decl_is_function(node) \
                and _cpp_is_const(node)
        if selector == "definition":
            return t in ("function_definition", "namespace_definition") or (
                t in ("class_specifier", "struct_specifier", "enum_specifier",
                      "union_specifier") and _cpp_has_body(node))
        if selector == "declaration":
            return t in ("declaration", "function_definition", "field_declaration",
                         "type_definition", "alias_declaration", "namespace_definition",
                         "template_declaration") or (
                t in ("class_specifier", "struct_specifier", "enum_specifier",
                      "union_specifier") and _cpp_has_body(node))
        if selector == "statement":
            if t == "compound_statement":
                return False
            if t.endswith("_statement") or t == "for_range_loop":
                return True
            return t == "declaration" and node.parent is not None \
                and node.parent.type == "compound_statement"
    return False


def find_nodes(source, selector, lang):
    """Return list of (start_byte, end_byte) for nodes matching the selector."""
    out = []
    stack = [source.tree.root_node]
    while stack:
        node = stack.pop()
        if node.end_byte > node.start_byte and not node.is_missing and node.type != "ERROR":
            if matches(selector, node, lang):
                out.append((node.start_byte, node.end_byte))
        stack.extend(reversed(node.children))
    return out
