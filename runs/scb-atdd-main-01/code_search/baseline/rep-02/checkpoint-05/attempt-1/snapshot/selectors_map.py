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
    if lang in NEW_LANGS:
        return matches_new(sel, lang, n)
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
        if not n.is_extra or n.type == "comment" or n.type in NEW_COMMENT_TYPES:
            if matches(sel, lang, n):
                key = (n.start_byte, n.end_byte)
                if key not in seen and n.end_byte > n.start_byte:
                    seen.add(key)
                    yield key
        stack.extend(reversed(n.children))


# --------------------------------------------------------------------------
# Rust / Java / Go / Haskell

NEW_LANGS = ("rust", "java", "go", "haskell")

_JAVA_NUM = {"decimal_integer_literal", "hex_integer_literal", "octal_integer_literal",
             "binary_integer_literal", "decimal_floating_point_literal",
             "hex_floating_point_literal"}

NT = {
    "rust": {
        "program": {"source_file"},
        "namespace": {"mod_item"},
        "import": {"use_declaration", "extern_crate_declaration"},
        "type_declaration": {"type_item"},
        "interface_declaration": {"trait_item"},
        "struct_declaration": {"struct_item", "union_item"},
        "enum_declaration": {"enum_item"},
        "field_declaration": {"field_declaration"},
        "variable_declaration": {"let_declaration"},
        "constant_declaration": {"const_item", "static_item"},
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
        "string_literal": {"string_literal", "raw_string_literal"},
        "numeric_literal": {"integer_literal", "float_literal"},
        "boolean_literal": {"boolean_literal"},
        "array_literal": {"array_expression"},
        "object_literal": {"struct_expression"},
        "attribute": {"attribute_item", "inner_attribute_item"},
        "annotation": {"attribute_item", "inner_attribute_item"},
        "access_modifier": {"visibility_modifier"},
        "comment": {"line_comment", "block_comment"},
        "type": {"primitive_type", "type_identifier", "generic_type", "reference_type",
                 "pointer_type", "array_type", "tuple_type", "scoped_type_identifier",
                 "function_type", "unit_type", "dynamic_type", "abstract_type",
                 "never_type"},
        "declaration": {"let_declaration", "const_item", "static_item", "function_item",
                        "function_signature_item", "struct_item", "enum_item", "union_item",
                        "trait_item", "type_item", "mod_item", "impl_item",
                        "use_declaration", "macro_definition"},
        "definition": {"function_item", "struct_item", "enum_item", "union_item",
                       "trait_item", "impl_item", "mod_item", "macro_definition"},
        "literal": {"string_literal", "raw_string_literal", "integer_literal",
                    "float_literal", "boolean_literal", "char_literal"},
    },
    "java": {
        "program": {"program"},
        "namespace": {"package_declaration"},
        "import": {"import_declaration"},
        "interface_declaration": {"interface_declaration", "annotation_type_declaration"},
        "class_declaration": {"class_declaration", "record_declaration"},
        "enum_declaration": {"enum_declaration"},
        "field_declaration": {"field_declaration", "constant_declaration"},
        "variable_declaration": {"local_variable_declaration"},
        "method_declaration": {"method_declaration", "constructor_declaration",
                               "compact_constructor_declaration"},
        "generic_type": {"generic_type"},
        "block": {"block", "constructor_body"},
        "return_statement": {"return_statement"},
        "throw_statement": {"throw_statement"},
        "break_statement": {"break_statement"},
        "continue_statement": {"continue_statement"},
        "if_statement": {"if_statement"},
        "switch_statement": {"switch_expression", "switch_statement"},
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
        "string_literal": {"string_literal", "text_block"},
        "numeric_literal": _JAVA_NUM,
        "boolean_literal": {"true", "false"},
        "null_literal": {"null_literal"},
        "array_literal": {"array_initializer"},
        "annotation": {"annotation", "marker_annotation"},
        "decorator": {"annotation", "marker_annotation"},
        "comment": {"line_comment", "block_comment"},
        "type": {"integral_type", "floating_point_type", "boolean_type", "void_type",
                 "type_identifier", "generic_type", "array_type", "scoped_type_identifier"},
        "declaration": {"class_declaration", "record_declaration", "interface_declaration",
                        "annotation_type_declaration", "enum_declaration",
                        "method_declaration", "constructor_declaration",
                        "field_declaration", "constant_declaration",
                        "local_variable_declaration"},
        "literal": _JAVA_NUM | {"string_literal", "text_block", "true", "false",
                                "null_literal", "character_literal"},
    },
    "go": {
        "program": {"source_file"},
        "namespace": {"package_clause"},
        "import": {"import_declaration"},
        "type_declaration": {"type_declaration"},
        "function_declaration": {"function_declaration"},
        "method_declaration": {"method_declaration", "method_elem", "method_spec"},
        "field_declaration": {"field_declaration"},
        "variable_declaration": {"var_declaration", "short_var_declaration"},
        "constant_declaration": {"const_declaration"},
        "generic_type": {"generic_type"},
        "block": {"block"},
        "return_statement": {"return_statement"},
        "break_statement": {"break_statement"},
        "continue_statement": {"continue_statement"},
        "if_statement": {"if_statement"},
        "switch_statement": {"expression_switch_statement", "type_switch_statement",
                             "select_statement"},
        "case_clause": {"expression_case", "type_case", "default_case",
                        "communication_case"},
        "for_statement": {"for_statement"},
        "assignment_expression": {"assignment_statement", "inc_statement",
                                  "dec_statement"},
        "call_expression": {"call_expression"},
        "member_expression": {"selector_expression"},
        "subscript_expression": {"index_expression"},
        "binary_expression": {"binary_expression"},
        "unary_expression": {"unary_expression"},
        "string_literal": {"interpreted_string_literal", "raw_string_literal"},
        "numeric_literal": {"int_literal", "float_literal", "imaginary_literal"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"nil"},
        "comment": {"comment"},
        "type": {"type_identifier", "qualified_type", "pointer_type", "slice_type",
                 "array_type", "map_type", "generic_type", "channel_type",
                 "function_type", "struct_type", "interface_type"},
        "declaration": {"function_declaration", "method_declaration", "type_declaration",
                        "var_declaration", "const_declaration", "short_var_declaration"},
        "literal": {"interpreted_string_literal", "raw_string_literal", "int_literal",
                    "float_literal", "imaginary_literal", "true", "false", "nil",
                    "rune_literal"},
    },
    "haskell": {
        "program": {"haskell"},
        "namespace": {"header"},
        "import": {"import"},
        "export": {"export"},
        "type_declaration": {"type_synomym", "data_type", "newtype", "type_family",
                             "data_family"},
        "class_declaration": {"class"},
        "block": {"do"},
        "if_statement": {"conditional"},
        "conditional_expression": {"conditional"},
        "switch_statement": {"case"},
        "case_clause": {"alternative"},
        "call_expression": {"apply"},
        "binary_expression": {"infix"},
        "unary_expression": {"negation"},
        "string_literal": {"string"},
        "numeric_literal": {"integer", "float"},
        "array_literal": {"list"},
        "object_literal": {"record"},
        "annotation": {"signature"},
        "comment": {"comment", "haddock"},
        "type": {"name", "qualified"},
        "declaration": {"function", "bind", "signature", "data_type", "newtype",
                        "type_synomym", "class", "instance", "type_family"},
        "definition": {"function", "bind", "data_type", "newtype", "class", "instance"},
        "literal": {"literal"},
    },
}

NEW_EXPR = {
    "rust": {"macro_invocation", "closure_expression", "array_expression",
             "struct_expression", "tuple_expression", "self", "char_literal"},
    "java": {"method_invocation", "field_access", "array_access", "lambda_expression",
             "object_creation_expression", "array_creation_expression", "this",
             "method_reference", "parenthesized_expression", "class_literal"},
    "go": {"composite_literal", "func_literal", "rune_literal"},
    "haskell": {"apply", "infix", "negation", "lambda", "conditional", "case", "let_in",
                "do", "list", "tuple", "parens", "literal", "list_comprehension",
                "left_section", "right_section", "record", "projection",
                "arithmetic_sequence", "lambda_case"},
}
NEW_OP_PARENTS = {
    "rust": {"binary_expression", "unary_expression", "assignment_expression",
             "compound_assignment_expr", "reference_expression"},
    "java": {"binary_expression", "unary_expression", "update_expression",
             "assignment_expression"},
    "go": {"binary_expression", "unary_expression", "assignment_statement",
           "inc_statement", "dec_statement"},
    "haskell": set(),
}
NEW_STMT = {
    "rust": {"let_declaration", "expression_statement", "empty_statement"},
    "java": {"local_variable_declaration", "block", "expression_statement"},
    "go": {"short_var_declaration", "var_declaration", "const_declaration",
           "type_declaration", "block"},
    "haskell": set(),
}
NEW_COMMENTS = {l: NT[l]["comment"] for l in NEW_LANGS}
_RUST_CLASS_BODY_OWNERS = {"impl_item", "trait_item"}


def _rust_in_impl(n):
    p = n.parent
    return p is not None and p.type == "declaration_list" and p.parent is not None \
        and p.parent.type in _RUST_CLASS_BODY_OWNERS


def _hs_in_class(n):
    p = n.parent
    return p is not None and p.type in ("class_declarations", "instance_declarations")


def _java_has_final(n):
    for c in n.children:
        if c.type == "modifiers":
            return any(m.type == "final" for m in c.children)
    return False


def _go_type_spec_kind(n, kind):
    if n.type != "type_spec":
        return False
    t = n.child_by_field_name("type")
    return t is not None and t.type == kind


_HS_DECL_PARENTS = {"declarations", "class_declarations", "instance_declarations",
                    "local_binds", "let", "where"}


def matches_new(sel, lang, n):
    t = n.type
    p = n.parent
    pt = p.type if p is not None else None
    if lang == "haskell" and t in ("function", "signature", "bind") and \
            pt not in _HS_DECL_PARENTS and sel != "type":
        return False
    if lang == "haskell" and sel == "type" and t == "function" and \
            pt not in _HS_DECL_PARENTS:
        return True
    if lang == "go" and pt == "import_spec" and sel in ("expression", "literal",
                                                        "string_literal"):
        return False
    if sel == "operator":
        if lang == "haskell":
            return t in ("operator", "constructor_operator") and n.is_named
        if n.is_named or p is None:
            return False
        return pt in NEW_OP_PARENTS[lang] and t not in NOT_OPS
    if sel == "access_modifier" and lang == "java":
        return (not n.is_named) and pt == "modifiers" and \
            t in ("public", "private", "protected")
    if not n.is_named:
        return False
    tbl = NT[lang]
    if sel == "module":
        sel = "program"
    if sel == "identifier":
        if lang == "haskell":
            return t in ("variable", "constructor", "name", "module_id", "field_name")
        return t.endswith("identifier") and t not in ("scoped_identifier",
                                                      "scoped_type_identifier")
    if sel == "expression":
        if lang == "haskell":
            return t in NEW_EXPR["haskell"] or (
                t in ("variable", "constructor") and pt == "match")
        if t == "parenthesized_expression" and p is not None and \
                p.child_by_field_name("condition") == n:
            return False
        return t.endswith("_expression") or t in NEW_EXPR[lang] or t in tbl["literal"]
    if sel == "statement":
        if lang == "haskell":
            return pt == "do" and t not in ("comment",)
        if lang == "rust":
            return t.endswith("_statement") or (t in NEW_STMT["rust"] and pt == "block")
        if t.endswith("_statement") or t in NEW_STMT[lang]:
            if t == "block" and pt not in ("block", "switch_block_statement_group"):
                return False
            if lang == "go" and t in ("var_declaration", "const_declaration",
                                      "type_declaration") and pt != "block":
                return False
            return True
        return False
    if sel == "parameter":
        if lang == "rust":
            return (t in ("parameter", "self_parameter", "variadic_parameter")
                    and pt == "parameters") or pt == "closure_parameters"
        if lang == "java":
            return (t in ("formal_parameter", "spread_parameter", "receiver_parameter")
                    and pt == "formal_parameters") or pt == "inferred_parameters" or (
                pt == "lambda_expression" and t == "identifier"
                and p.child_by_field_name("parameters") == n)
        if lang == "go":
            return t in ("parameter_declaration", "variadic_parameter_declaration") \
                and pt == "parameter_list" and p.parent is not None \
                and p.parent.child_by_field_name("result") != p
        return pt == "patterns"
    if sel == "argument":
        if lang == "rust":
            return pt == "arguments"
        if lang in ("java", "go"):
            return pt == "argument_list"
        return pt == "apply" and p.child_by_field_name("argument") == n
    if lang == "rust":
        if sel == "function_declaration":
            return t in ("function_item", "function_signature_item") and not _rust_in_impl(n)
        if sel == "method_declaration":
            return t in ("function_item", "function_signature_item") and _rust_in_impl(n)
        if sel == "class_declaration":
            return False
    if lang == "go":
        if sel == "interface_declaration":
            return _go_type_spec_kind(n, "interface_type")
        if sel == "struct_declaration":
            return _go_type_spec_kind(n, "struct_type")
        if sel == "array_literal" or sel == "object_literal":
            if t != "composite_literal":
                return False
            ty = n.child_by_field_name("type")
            tt = ty.type if ty is not None else None
            if sel == "array_literal":
                return tt in ("slice_type", "array_type", "implicit_length_array_type")
            return tt not in ("slice_type", "array_type", "implicit_length_array_type")
        if sel == "definition":
            return t in ("function_declaration", "method_declaration", "type_spec",
                         "type_alias")
    if lang == "java":
        if sel == "constant_declaration":
            return t in ("field_declaration", "local_variable_declaration") \
                and _java_has_final(n) or t == "constant_declaration"
        if sel == "definition":
            if t in ("class_declaration", "record_declaration", "interface_declaration",
                     "enum_declaration", "annotation_type_declaration",
                     "constructor_declaration"):
                return True
            return t == "method_declaration" and n.child_by_field_name("body") is not None
        if sel == "else_clause":
            return p is not None and pt == "if_statement" and \
                p.child_by_field_name("alternative") == n
    if lang == "haskell":
        if sel == "function_declaration":
            return t in ("function", "bind") and not _hs_in_class(n) and \
                pt == "declarations"
        if sel == "method_declaration":
            return t in ("function", "bind", "signature") and _hs_in_class(n)
        if sel == "variable_declaration":
            return t == "bind" and pt in ("declarations", "local_binds", "let")
        if sel == "boolean_literal":
            return t == "constructor" and n.text in (b"True", b"False")
    return t in tbl.get(sel, ())


NEW_COMMENT_TYPES = set().union(*NEW_COMMENTS.values())
