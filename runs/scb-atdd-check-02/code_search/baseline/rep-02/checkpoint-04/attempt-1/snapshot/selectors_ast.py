"""Language-agnostic AST node selectors mapped onto tree-sitter node types."""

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

# Simple type-name mappings: selector -> lang -> set of tree-sitter node types.
_T = {
    "program": {"python": {"module"}, "javascript": {"program"}, "cpp": {"translation_unit"}},
    "module": {"python": {"module"}, "javascript": {"program"}, "cpp": {"translation_unit"}},
    "namespace": {"cpp": {"namespace_definition"}},
    "import": {"python": {"import_statement", "import_from_statement",
                          "future_import_statement"},
               "javascript": {"import_statement"},
               "cpp": {"preproc_include"}},
    "export": {"javascript": {"export_statement"}},
    "type_declaration": {"python": {"type_alias_statement"},
                         "cpp": {"type_definition", "alias_declaration"}},
    "interface_declaration": {},
    "generic_type": {"python": {"generic_type"}, "cpp": {"template_type"}},
    "type": {"python": {"type"},
             "cpp": {"primitive_type", "type_identifier", "sized_type_specifier",
                     "template_type", "placeholder_type_specifier"}},
    "block": {"python": {"block"}, "javascript": {"statement_block"},
              "cpp": {"compound_statement"}},
    "return_statement": {l: {"return_statement"} for l in ("python", "javascript", "cpp")},
    "throw_statement": {"python": {"raise_statement"}, "javascript": {"throw_statement"},
                        "cpp": {"throw_statement"}},
    "break_statement": {l: {"break_statement"} for l in ("python", "javascript", "cpp")},
    "continue_statement": {l: {"continue_statement"} for l in ("python", "javascript", "cpp")},
    "if_statement": {l: {"if_statement"} for l in ("python", "javascript", "cpp")},
    "else_clause": {"python": {"else_clause", "elif_clause"}, "javascript": {"else_clause"},
                    "cpp": {"else_clause"}},
    "switch_statement": {"python": {"match_statement"}, "javascript": {"switch_statement"},
                         "cpp": {"switch_statement"}},
    "case_clause": {"python": {"case_clause"},
                    "javascript": {"switch_case", "switch_default"},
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
        "cpp": {"assignment_expression"}},
    "call_expression": {"python": {"call"}, "javascript": {"call_expression"},
                        "cpp": {"call_expression"}},
    "member_expression": {"python": {"attribute"}, "javascript": {"member_expression"},
                          "cpp": {"field_expression"}},
    "subscript_expression": {"python": {"subscript"},
                             "javascript": {"subscript_expression"},
                             "cpp": {"subscript_expression"}},
    "binary_expression": {
        "python": {"binary_operator", "boolean_operator", "comparison_operator"},
        "javascript": {"binary_expression"}, "cpp": {"binary_expression"}},
    "unary_expression": {
        "python": {"unary_operator", "not_operator"},
        "javascript": {"unary_expression", "update_expression"},
        "cpp": {"unary_expression", "update_expression", "pointer_expression"}},
    "conditional_expression": {"python": {"conditional_expression"},
                               "javascript": {"ternary_expression"},
                               "cpp": {"conditional_expression"}},
    "string_literal": {"python": {"string"}, "javascript": {"string", "template_string"},
                       "cpp": {"string_literal", "raw_string_literal"}},
    "numeric_literal": {"python": {"integer", "float"}, "javascript": {"number"},
                        "cpp": {"number_literal"}},
    "boolean_literal": {l: {"true", "false"} for l in ("python", "javascript", "cpp")},
    "null_literal": {"python": {"none"}, "javascript": {"null"}, "cpp": {"null"}},
    "array_literal": {"python": {"list"}, "javascript": {"array"}},
    "object_literal": {"python": {"dictionary"}, "javascript": {"object"}},
    "decorator": {"python": {"decorator"}, "javascript": {"decorator"}},
    "annotation": {"python": {"decorator"}, "javascript": {"decorator"},
                   "cpp": {"attribute_declaration"}},
    "attribute": {"cpp": {"attribute_declaration"}},
    "access_modifier": {"cpp": {"access_specifier"}},
    "identifier": {
        "python": {"identifier"},
        "javascript": {"identifier", "property_identifier", "shorthand_property_identifier",
                       "shorthand_property_identifier_pattern", "private_property_identifier"},
        "cpp": {"identifier", "field_identifier", "type_identifier",
                "namespace_identifier"}},
    "comment": {l: {"comment"} for l in ("python", "javascript", "cpp")},
}

_LITERAL_EXTRA = {
    "python": {"concatenated_string", "tuple", "set"},
    "javascript": {"regex", "undefined"},
    "cpp": {"char_literal", "concatenated_string", "user_defined_literal"},
}
_EXPR_EXTRA = {
    "python": {"lambda", "await", "parenthesized_expression", "list_comprehension",
               "dictionary_comprehension", "set_comprehension", "generator_expression"},
    "javascript": {"arrow_function", "function_expression", "function", "await_expression",
                   "new_expression", "parenthesized_expression", "sequence_expression",
                   "yield_expression", "class"},
    "cpp": {"cast_expression", "sizeof_expression", "new_expression", "delete_expression",
            "lambda_expression", "parenthesized_expression", "comma_expression"},
}


def _types(sel, lang):
    return _T.get(sel, {}).get(lang, set())


def _literal_types(lang):
    s = set(_LITERAL_EXTRA[lang])
    for k in ("string_literal", "numeric_literal", "boolean_literal", "null_literal",
              "array_literal", "object_literal"):
        s |= _types(k, lang)
    return s


def _expression_types(lang):
    s = _literal_types(lang) | _EXPR_EXTRA[lang]
    for k in ("assignment_expression", "call_expression", "member_expression",
              "subscript_expression", "binary_expression", "unary_expression",
              "conditional_expression"):
        s |= _types(k, lang)
    return s


# ---------------------------------------------------------------- predicates

def _has_function_declarator(node):
    for c in node.children:
        if c.type == "function_declarator":
            return True
        if c.type in ("pointer_declarator", "reference_declarator") and \
                _has_function_declarator(c):
            return True
    return False


def _py_in_class(node):
    p = node.parent
    if p is not None and p.type == "decorated_definition":
        p = p.parent
    return p is not None and p.type == "block" and p.parent is not None \
        and p.parent.type == "class_definition"


def _py_stmt_assignment(node):
    return node.type == "assignment" and node.parent is not None \
        and node.parent.type == "expression_statement"


def _is_constant_name(name):
    return name.isupper() or (any(ch.isalpha() for ch in name) and
                              name.upper() == name)


def _cpp_is_method(node):
    if node.type == "function_definition":
        p = node.parent
        if p is not None and p.type in ("field_declaration_list",):
            return True
        if p is not None and p.type == "template_declaration" and p.parent is not None \
                and p.parent.type == "field_declaration_list":
            return True
        decl = node.child_by_field_name("declarator")
        while decl is not None and decl.type in ("pointer_declarator",
                                                 "reference_declarator"):
            decl = decl.child_by_field_name("declarator")
        if decl is not None and decl.type == "function_declarator":
            name = decl.child_by_field_name("declarator")
            if name is not None and name.type == "qualified_identifier":
                return True
        return False
    if node.type == "field_declaration":
        return _has_function_declarator(node)
    return False


def _cpp_var_decl(node):
    return node.type == "declaration" and not _has_function_declarator(node)


def _cpp_const(node):
    if not _cpp_var_decl(node) and not (node.type == "field_declaration"
                                       and not _has_function_declarator(node)):
        return False
    for c in node.children:
        if c.type == "type_qualifier" and c.text in (b"const", b"constexpr", b"constinit"):
            return True
        if c.type in ("constexpr",):
            return True
    return False


def make_matcher(sel, lang):
    """Return a predicate node -> bool for the selector in the language, or None."""
    if sel in ("literal",):
        ts = _literal_types(lang)
        return lambda n: n.is_named and n.type in ts
    if sel == "expression":
        ts = _expression_types(lang)
        return lambda n: n.is_named and n.type in ts
    if sel == "statement":
        def stmt(n):
            if not n.is_named:
                return False
            t = n.type
            if t.endswith("_statement") or t == "for_range_loop":
                return True
            if lang == "python":
                return t in ("function_definition", "class_definition",
                             "decorated_definition")
            if lang == "javascript":
                return t in ("lexical_declaration", "variable_declaration",
                             "function_declaration", "generator_function_declaration",
                             "class_declaration")
            return t == "declaration" and n.parent is not None and \
                n.parent.type in ("compound_statement",)
        return stmt
    if sel == "operator":
        def op(n):
            if n.is_named or n.parent is None:
                return False
            p = n.parent
            for i, c in enumerate(p.children):
                if c == n:
                    f = p.field_name_for_child(i)
                    return f in ("operator", "operators")
            return False
        return op
    if sel == "argument":
        parents = {"python": "argument_list", "javascript": "arguments",
                   "cpp": "argument_list"}[lang]
        return lambda n: n.is_named and n.type != "comment" and n.parent is not None \
            and n.parent.type == parents
    if sel == "parameter":
        if lang == "cpp":
            ts = {"parameter_declaration", "optional_parameter_declaration",
                  "variadic_parameter_declaration"}
            return lambda n: n.type in ts
        if lang == "python":
            parents = {"parameters", "lambda_parameters"}
        else:
            parents = {"formal_parameters"}

        def param(n):
            if not n.is_named or n.type == "comment" or n.parent is None:
                return False
            if n.parent.type in parents:
                return True
            if lang == "javascript" and n.parent.type == "arrow_function":
                return n.parent.child_by_field_name("parameter") == n
            return False
        return param
    if sel == "function_declaration":
        if lang == "python":
            return lambda n: n.type == "function_definition"
        if lang == "javascript":
            return lambda n: n.type in ("function_declaration",
                                        "generator_function_declaration")
        return lambda n: n.type == "function_definition" or (
            n.type == "declaration" and _has_function_declarator(n))
    if sel == "method_declaration":
        if lang == "python":
            return lambda n: n.type == "function_definition" and _py_in_class(n)
        if lang == "javascript":
            return lambda n: n.type == "method_definition"
        return lambda n: n.type in ("function_definition", "field_declaration") \
            and _cpp_is_method(n)
    if sel == "class_declaration":
        if lang == "python":
            return lambda n: n.type == "class_definition"
        if lang == "javascript":
            return lambda n: n.is_named and n.type in ("class_declaration", "class")
        return lambda n: n.type == "class_specifier" and \
            n.child_by_field_name("body") is not None
    if sel == "struct_declaration":
        if lang != "cpp":
            return None
        return lambda n: n.type == "struct_specifier" and \
            n.child_by_field_name("body") is not None
    if sel == "enum_declaration":
        if lang != "cpp":
            return None
        return lambda n: n.type == "enum_specifier" and \
            n.child_by_field_name("body") is not None
    if sel == "field_declaration":
        if lang == "python":
            return lambda n: _py_stmt_assignment(n) and _py_in_class(n.parent)
        if lang == "javascript":
            return lambda n: n.type == "field_definition"
        return lambda n: n.type == "field_declaration" and not _has_function_declarator(n)
    if sel == "variable_declaration":
        if lang == "python":
            return _py_stmt_assignment
        if lang == "javascript":
            return lambda n: n.type in ("lexical_declaration", "variable_declaration")
        return _cpp_var_decl
    if sel == "constant_declaration":
        if lang == "python":
            def pyconst(n):
                if not _py_stmt_assignment(n):
                    return False
                left = n.child_by_field_name("left")
                return left is not None and left.type == "identifier" and \
                    _is_constant_name(left.text.decode("utf-8", "replace"))
            return pyconst
        if lang == "javascript":
            return lambda n: n.type == "lexical_declaration" and n.child_count > 0 \
                and n.children[0].type == "const"
        return _cpp_const
    if sel == "definition":
        if lang == "python":
            return lambda n: n.type in ("function_definition", "class_definition")
        if lang == "javascript":
            return lambda n: n.type in ("function_declaration",
                                        "generator_function_declaration",
                                        "class_declaration", "method_definition")
        return lambda n: n.type in ("function_definition", "namespace_definition") or (
            n.type in ("class_specifier", "struct_specifier", "enum_specifier",
                       "union_specifier") and n.child_by_field_name("body") is not None)
    if sel == "declaration":
        subs = [make_matcher(s, lang) for s in
                ("variable_declaration", "function_declaration", "class_declaration",
                 "struct_declaration", "enum_declaration", "type_declaration",
                 "field_declaration", "method_declaration")]
        subs = [s for s in subs if s is not None]
        return lambda n: any(s(n) for s in subs)
    ts = _types(sel, lang)
    if not ts:
        return None
    if sel == "type" and lang == "cpp":
        def cpptype(n):
            if not n.is_named or n.type not in ts:
                return False
            p = n.parent
            if n.type == "type_identifier" and p is not None and p.type in (
                    "class_specifier", "struct_specifier", "enum_specifier",
                    "union_specifier") and p.child_by_field_name("name") == n:
                return False
            return True
        return cpptype
    return lambda n: n.is_named and n.type in ts


def find_nodes(pred, root, src):
    """Return (start_byte, end_byte) for every matching node, in pre-order."""
    out = []
    stack = [root]
    while stack:
        node = stack.pop()
        if pred(node):
            s, e = node.start_byte, node.end_byte
            while e > s and src[e - 1:e] in (b"\n", b"\r", b" ", b"\t"):
                e -= 1
            out.append((s, e))
        stack.extend(reversed(node.children))
    return out
