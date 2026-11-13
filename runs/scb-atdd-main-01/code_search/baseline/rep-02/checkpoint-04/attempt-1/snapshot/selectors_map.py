"""Mapping of generic selector node types onto tree-sitter node types."""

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

ROOTS = {"module", "program", "translation_unit"}

# Simple type-name mappings: selector -> lang -> set of tree-sitter types.
T = {
    "program": {"python": {"module"}, "javascript": {"program"}, "cpp": {"translation_unit"}},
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
    "interface_declaration": {},
    "enum_declaration": {"cpp": {"enum_specifier"}},
    "generic_type": {"python": {"generic_type"}, "cpp": {"template_type"}},
    "block": {"python": {"block"}, "javascript": {"statement_block"}, "cpp": {"compound_statement"}},
    "return_statement": {l: {"return_statement"} for l in ("python", "javascript", "cpp")},
    "throw_statement": {"python": {"raise_statement"}, "javascript": {"throw_statement"},
                        "cpp": {"throw_statement"}},
    "break_statement": {l: {"break_statement"} for l in ("python", "javascript", "cpp")},
    "continue_statement": {l: {"continue_statement"} for l in ("python", "javascript", "cpp")},
    "if_statement": {l: {"if_statement"} for l in ("python", "javascript", "cpp")},
    "else_clause": {l: {"else_clause"} for l in ("python", "javascript", "cpp")},
    "switch_statement": {"python": {"match_statement"}, "javascript": {"switch_statement"},
                         "cpp": {"switch_statement"}},
    "case_clause": {"python": {"case_clause"}, "javascript": {"switch_case", "switch_default"},
                    "cpp": {"case_statement"}},
    "for_statement": {"python": {"for_statement"},
                      "javascript": {"for_statement", "for_in_statement"},
                      "cpp": {"for_statement", "for_range_loop"}},
    "while_statement": {l: {"while_statement"} for l in ("python", "javascript", "cpp")},
    "do_while_statement": {"javascript": {"do_statement"}, "cpp": {"do_statement"}},
    "try_statement": {l: {"try_statement"} for l in ("python", "javascript", "cpp")},
    "catch_clause": {"python": {"except_clause", "except_group_clause"},
                     "javascript": {"catch_clause"}, "cpp": {"catch_clause"}},
    "finally_clause": {"python": {"finally_clause"}, "javascript": {"finally_clause"}},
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
        "javascript": {"binary_expression"},
        "cpp": {"binary_expression"},
    },
    "unary_expression": {
        "python": {"unary_operator", "not_operator"},
        "javascript": {"unary_expression", "update_expression"},
        "cpp": {"unary_expression", "update_expression", "pointer_expression"},
    },
    "conditional_expression": {"python": {"conditional_expression"},
                               "javascript": {"ternary_expression"},
                               "cpp": {"conditional_expression"}},
    "string_literal": {"python": {"string"}, "javascript": {"string", "template_string"},
                       "cpp": {"string_literal", "raw_string_literal"}},
    "numeric_literal": {"python": {"integer", "float"}, "javascript": {"number"},
                        "cpp": {"number_literal"}},
    "boolean_literal": {l: {"true", "false"} for l in ("python", "javascript", "cpp")},
    "null_literal": {"python": {"none"}, "javascript": {"null", "undefined"}, "cpp": {"null"}},
    "array_literal": {"python": {"list"}, "javascript": {"array"}},
    "object_literal": {"python": {"dictionary"}, "javascript": {"object"}},
    "decorator": {"python": {"decorator"}, "javascript": {"decorator"}},
    "attribute": {"python": {"attribute"}, "cpp": {"attribute_declaration"}},
    "access_modifier": {"cpp": {"access_specifier"}},
    "comment": {l: {"comment"} for l in ("python", "javascript", "cpp")},
    "type": {"python": {"type"},
             "cpp": {"primitive_type", "type_identifier", "sized_type_specifier",
                     "template_type", "placeholder_type_specifier", "type_descriptor"}},
    "annotation": {"python": {"type"}},
}
T["module"] = T["program"]
T["literal"] = {
    l: (T["string_literal"].get(l, set()) | T["numeric_literal"].get(l, set())
        | T["boolean_literal"].get(l, set()) | T["null_literal"].get(l, set()))
    for l in ("python", "javascript", "cpp")
}
T["literal"]["cpp"] = T["literal"]["cpp"] | {"char_literal", "concatenated_string"}
T["literal"]["python"] = T["literal"]["python"] | {"concatenated_string"}

EXPR_EXTRA = {
    "python": {"call", "attribute", "subscript", "binary_operator", "boolean_operator",
               "comparison_operator", "unary_operator", "not_operator",
               "conditional_expression", "lambda", "await", "parenthesized_expression",
               "named_expression", "list_comprehension", "dictionary_comprehension",
               "set_comprehension", "generator_expression", "list", "dictionary", "set",
               "tuple", "concatenated_string"},
    "javascript": {"arrow_function", "function_expression", "function", "array", "object",
                   "class", "regex", "this", "super"},
    "cpp": {"lambda_expression", "char_literal", "concatenated_string", "this",
            "initializer_list"},
}

OP_PARENTS = {
    "python": {"binary_operator", "boolean_operator", "comparison_operator", "unary_operator",
               "not_operator", "augmented_assignment", "assignment", "named_expression"},
    "javascript": {"binary_expression", "unary_expression", "update_expression",
                   "assignment_expression", "augmented_assignment_expression"},
    "cpp": {"binary_expression", "unary_expression", "update_expression",
            "assignment_expression", "pointer_expression"},
}
NOT_OPS = {"(", ")", ",", ":", ";", "[", "]", "{", "}"}

STATEMENT_EXTRA = {
    "python": {"function_definition", "class_definition", "decorated_definition"},
    "javascript": {"lexical_declaration", "variable_declaration", "function_declaration",
                   "generator_function_declaration", "class_declaration", "statement_block"},
    "cpp": {"declaration", "function_definition", "type_definition", "alias_declaration",
            "namespace_definition", "template_declaration", "case_statement",
            "for_range_loop"},
}
STATEMENT_PARENTS = {"module", "block", "program", "statement_block", "translation_unit",
                     "compound_statement", "declaration_list"}


def _named_kids(n):
    return [c for c in n.children if c.is_named and not c.is_extra]


def _in_class(n, lang):
    """Return True if a function node is directly within a class body."""
    p = n.parent
    if lang == "python":
        if p is not None and p.type == "decorated_definition":
            p = p.parent
        return p is not None and p.type == "block" and p.parent is not None \
            and p.parent.type == "class_definition"
    if lang == "cpp":
        if p is not None and p.type == "template_declaration":
            p = p.parent
        return p is not None and p.type == "field_declaration_list"
    return False


def _cpp_func_declarator(n):
    d = n.child_by_field_name("declarator")
    while d is not None and d.type in ("pointer_declarator", "reference_declarator"):
        d = d.child_by_field_name("declarator") or (_named_kids(d)[-1] if _named_kids(d) else None)
    return d if d is not None and d.type == "function_declarator" else None


def _cpp_is_method_def(n):
    if _in_class(n, "cpp"):
        return True
    fd = _cpp_func_declarator(n)
    if fd is not None:
        inner = fd.child_by_field_name("declarator")
        if inner is not None and inner.type == "qualified_identifier":
            return True
    return False


def _cpp_has_const(n):
    for c in n.children:
        if c.type == "type_qualifier" and c.text in (b"const", b"constexpr"):
            return True
    return False


def _py_assign_target_upper(n):
    left = n.child_by_field_name("left")
    if left is None or left.type != "identifier":
        return False
    name = left.text.decode("utf-8", "replace")
    return name.isupper() and any(ch.isalpha() for ch in name)


def matches(sel, lang, n):
    t = n.type
    if sel == "operator":
        if n.is_named or n.parent is None:
            return False
        return n.parent.type in OP_PARENTS[lang] and t not in NOT_OPS
    if not n.is_named:
        return False
    m = T.get(sel)
    if m is not None:
        return t in m.get(lang, ())
    p = n.parent
    pt = p.type if p is not None else None
    if sel == "identifier":
        if lang == "python":
            return t == "identifier"
        return t.endswith("identifier") and t != "qualified_identifier"
    if sel == "expression":
        if lang == "python":
            return t in EXPR_EXTRA["python"] or t in T["literal"]["python"]
        if t == "parenthesized_expression" and p is not None and (
                pt == "condition_clause"
                or p.child_by_field_name("condition") == n):
            return False
        return (t.endswith("_expression") or t in EXPR_EXTRA[lang]
                or t in T["literal"][lang])
    if sel == "statement":
        if t.endswith("_statement") or t in STATEMENT_EXTRA[lang]:
            if lang == "cpp" and t == "declaration" and pt not in STATEMENT_PARENTS:
                return False
            return True
        return False
    if sel == "parameter":
        if lang == "cpp":
            return t in ("parameter_declaration", "optional_parameter_declaration",
                         "variadic_parameter_declaration") and pt == "parameter_list"
        if lang == "javascript":
            return pt == "formal_parameters" or (pt == "arrow_function" and
                                                  p.child_by_field_name("parameter") == n)
        return pt in ("parameters", "lambda_parameters")
    if sel == "argument":
        if lang == "javascript":
            return pt == "arguments"
        return pt == "argument_list"
    if sel == "function_declaration":
        if lang == "python":
            return t == "function_definition" and not _in_class(n, lang)
        if lang == "javascript":
            return t in ("function_declaration", "generator_function_declaration")
        if t == "function_definition":
            return not _cpp_is_method_def(n)
        if t == "declaration":
            return _cpp_func_declarator(n) is not None
        return False
    if sel == "method_declaration":
        if lang == "python":
            return t == "function_definition" and _in_class(n, lang)
        if lang == "javascript":
            return t == "method_definition"
        if t == "function_definition":
            return _cpp_is_method_def(n)
        if t == "field_declaration":
            return _cpp_func_declarator(n) is not None
        return False
    if sel == "class_declaration":
        if lang == "python":
            return t == "class_definition"
        if lang == "javascript":
            return t == "class_declaration"
        return t == "class_specifier" and n.child_by_field_name("body") is not None
    if sel == "struct_declaration":
        return lang == "cpp" and t == "struct_specifier" and \
            n.child_by_field_name("body") is not None
    if sel == "field_declaration":
        if lang == "javascript":
            return t == "field_definition"
        if lang == "cpp":
            return t == "field_declaration" and _cpp_func_declarator(n) is None
        return False
    if sel == "variable_declaration":
        if lang == "javascript":
            return t in ("lexical_declaration", "variable_declaration")
        if lang == "cpp":
            return t == "declaration" and _cpp_func_declarator(n) is None
        return t == "assignment" and pt == "expression_statement"
    if sel == "constant_declaration":
        if lang == "javascript":
            return t == "lexical_declaration" and n.children and n.children[0].type == "const"
        if lang == "cpp":
            return t == "declaration" and _cpp_func_declarator(n) is None and _cpp_has_const(n)
        return t == "assignment" and pt == "expression_statement" and _py_assign_target_upper(n)
    if sel == "declaration":
        if lang == "python":
            return t in ("function_definition", "class_definition", "global_statement",
                         "nonlocal_statement")
        if lang == "javascript":
            return t in ("lexical_declaration", "variable_declaration", "function_declaration",
                         "generator_function_declaration", "class_declaration")
        return t in ("declaration", "field_declaration", "type_definition",
                     "alias_declaration")
    if sel == "definition":
        if lang == "python":
            return t in ("function_definition", "class_definition")
        if lang == "javascript":
            return t in ("function_declaration", "generator_function_declaration",
                         "class_declaration", "method_definition")
        if t in ("function_definition", "namespace_definition"):
            return True
        return t in ("class_specifier", "struct_specifier", "enum_specifier",
                     "union_specifier") and n.child_by_field_name("body") is not None
    return False


def search(sel, lang, root):
    """Yield (start_byte, end_byte) in pre-order for nodes matching the selector."""
    seen = set()
    stack = [root]
    while stack:
        n = stack.pop()
        if not n.is_extra or n.type == "comment":
            if matches(sel, lang, n):
                key = (n.start_byte, n.end_byte)
                if key not in seen and n.end_byte > n.start_byte:
                    seen.add(key)
                    yield key
        stack.extend(reversed(n.children))
