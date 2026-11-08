"""Generic AST node-type selectors mapped onto tree-sitter grammars (python, javascript, cpp)."""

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
}

_PARAM_PARENTS = {"parameters", "lambda_parameters", "formal_parameters", "parameter_list"}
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
        return t.endswith("_statement") or t in {"expression_statement"}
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
