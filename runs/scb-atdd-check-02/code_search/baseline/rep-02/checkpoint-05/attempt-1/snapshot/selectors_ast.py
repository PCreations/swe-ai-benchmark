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
    if lang in NEW_LANGS:
        return _make_new(sel, lang)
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


# ================================================================ new languages
NEW_LANGS = {"rust", "java", "go", "haskell"}

_N = {
    "rust": {
        "program": {"source_file"}, "module": {"source_file", "mod_item"},
        "namespace": {"mod_item"},
        "import": {"use_declaration", "extern_crate_declaration"},
        "variable_declaration": {"let_declaration", "static_item"},
        "constant_declaration": {"const_item"},
        "type_declaration": {"type_item"},
        "function_declaration": {"function_item", "function_signature_item"},
        "interface_declaration": {"trait_item"},
        "struct_declaration": {"struct_item"},
        "enum_declaration": {"enum_item"},
        "field_declaration": {"field_declaration"},
        "generic_type": {"generic_type"},
        "parameter": {"parameter", "self_parameter", "variadic_parameter"},
        "block": {"block"},
        "statement": {"expression_statement", "let_declaration", "empty_statement"},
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
        "annotation": {"attribute_item", "inner_attribute_item"},
        "attribute": {"attribute_item", "inner_attribute_item"},
        "access_modifier": {"visibility_modifier"},
        "identifier": {"identifier", "field_identifier", "type_identifier",
                       "shorthand_field_identifier"},
        "comment": {"line_comment", "block_comment"},
        "type": {"primitive_type", "type_identifier", "generic_type", "reference_type",
                 "pointer_type", "array_type", "tuple_type", "scoped_type_identifier",
                 "unit_type", "function_type", "dynamic_type", "abstract_type",
                 "never_type", "bounded_type"},
        "definition": {"function_item", "struct_item", "enum_item", "trait_item",
                       "impl_item", "mod_item", "union_item", "type_item",
                       "macro_definition", "const_item", "static_item"},
        "_literal_extra": {"char_literal"},
        "_expr_extra": {"closure_expression", "await_expression", "try_expression",
                        "type_cast_expression", "range_expression", "tuple_expression",
                        "parenthesized_expression", "unit_expression", "if_expression",
                        "match_expression", "async_block", "unsafe_block"},
    },
    "java": {
        "program": {"program"}, "module": {"program"},
        "namespace": {"package_declaration"},
        "import": {"import_declaration"},
        "export": {"exports_module_directive"},
        "variable_declaration": {"local_variable_declaration"},
        "function_declaration": {"method_declaration", "constructor_declaration"},
        "method_declaration": {"method_declaration", "constructor_declaration",
                               "compact_constructor_declaration"},
        "class_declaration": {"class_declaration", "record_declaration"},
        "interface_declaration": {"interface_declaration", "annotation_type_declaration"},
        "enum_declaration": {"enum_declaration"},
        "field_declaration": {"field_declaration", "constant_declaration"},
        "generic_type": {"generic_type"},
        "parameter": {"formal_parameter", "spread_parameter", "receiver_parameter",
                      "catch_formal_parameter"},
        "block": {"block", "constructor_body"},
        "return_statement": {"return_statement"},
        "throw_statement": {"throw_statement"},
        "break_statement": {"break_statement"},
        "continue_statement": {"continue_statement"},
        "if_statement": {"if_statement"},
        "switch_statement": {"switch_expression"},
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
        "binary_expression": {"binary_expression", "instanceof_expression"},
        "unary_expression": {"unary_expression", "update_expression"},
        "conditional_expression": {"ternary_expression"},
        "string_literal": {"string_literal"},
        "numeric_literal": {"decimal_integer_literal", "hex_integer_literal",
                            "octal_integer_literal", "binary_integer_literal",
                            "decimal_floating_point_literal", "hex_floating_point_literal"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"null_literal"},
        "array_literal": {"array_initializer"},
        "annotation": {"annotation", "marker_annotation"},
        "decorator": {"annotation", "marker_annotation"},
        "identifier": {"identifier", "type_identifier"},
        "comment": {"line_comment", "block_comment"},
        "type": {"integral_type", "floating_point_type", "boolean_type", "void_type",
                 "type_identifier", "generic_type", "array_type",
                 "scoped_type_identifier"},
        "definition": {"class_declaration", "record_declaration", "interface_declaration",
                       "annotation_type_declaration", "enum_declaration",
                       "method_declaration", "constructor_declaration"},
        "_literal_extra": {"character_literal", "class_literal"},
        "_expr_extra": {"lambda_expression", "cast_expression", "object_creation_expression",
                        "array_creation_expression", "parenthesized_expression",
                        "method_reference", "switch_expression"},
    },
    "go": {
        "program": {"source_file"}, "module": {"source_file"},
        "namespace": {"package_clause"},
        "import": {"import_declaration"},
        "variable_declaration": {"var_declaration", "short_var_declaration"},
        "constant_declaration": {"const_declaration"},
        "type_declaration": {"type_declaration"},
        "function_declaration": {"function_declaration"},
        "method_declaration": {"method_declaration", "method_elem"},
        "field_declaration": {"field_declaration"},
        "generic_type": {"generic_type"},
        "parameter": {"parameter_declaration", "variadic_parameter_declaration"},
        "block": {"block"},
        "return_statement": {"return_statement"},
        "break_statement": {"break_statement"},
        "continue_statement": {"continue_statement"},
        "if_statement": {"if_statement"},
        "switch_statement": {"expression_switch_statement", "type_switch_statement",
                             "select_statement"},
        "case_clause": {"expression_case", "default_case", "type_case",
                        "communication_case"},
        "assignment_expression": {"assignment_statement"},
        "call_expression": {"call_expression"},
        "member_expression": {"selector_expression"},
        "subscript_expression": {"index_expression", "slice_expression"},
        "binary_expression": {"binary_expression"},
        "unary_expression": {"unary_expression"},
        "string_literal": {"interpreted_string_literal", "raw_string_literal"},
        "numeric_literal": {"int_literal", "float_literal", "imaginary_literal"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"nil"},
        "identifier": {"identifier", "field_identifier", "type_identifier",
                       "package_identifier"},
        "comment": {"comment"},
        "type": {"type_identifier", "qualified_type", "pointer_type", "slice_type",
                 "array_type", "map_type", "channel_type", "function_type",
                 "generic_type", "struct_type", "interface_type"},
        "definition": {"function_declaration", "method_declaration", "type_declaration"},
        "_literal_extra": {"rune_literal"},
        "_expr_extra": {"func_literal", "parenthesized_expression",
                        "type_assertion_expression", "type_conversion_expression",
                        "composite_literal"},
    },
    "haskell": {
        "program": {"haskell"}, "module": {"haskell"},
        "import": {"import"},
        "export": {"export", "module_export"},
        "type_declaration": {"type_synomym", "data_type", "newtype", "type_family"},
        "class_declaration": {"class"},
        "field_declaration": {"field"},
        "switch_statement": {"case"},
        "case_clause": {"alternative"},
        "if_statement": {"conditional", "multi_way_if"},
        "conditional_expression": {"conditional", "multi_way_if"},
        "binary_expression": {"infix"},
        "unary_expression": {"negation"},
        "member_expression": {"projection"},
        "string_literal": {"string"},
        "numeric_literal": {"integer", "float"},
        "array_literal": {"list"},
        "object_literal": {"record"},
        "annotation": {"pragma"},
        "identifier": {"variable", "name", "constructor"},
        "comment": {"comment", "haddock"},
        "definition": {"function", "bind", "data_type", "newtype", "class", "instance",
                       "type_synomym", "type_family"},
        "_literal_extra": {"char"},
        "_expr_extra": {"apply", "lambda", "let_in", "do", "tuple", "parens",
                        "list_comprehension", "left_section", "right_section",
                        "lambda_case", "arithmetic_sequence"},
    },
}

_TYPE_DECL_PARENTS = {
    "rust": {"struct_item", "enum_item", "trait_item", "type_item", "union_item"},
    "go": {"type_spec", "type_alias", "type_parameter_declaration"},
}


def _field_of(n):
    p = n.parent
    if p is None:
        return None
    for i, c in enumerate(p.children):
        if c == n:
            return p.field_name_for_child(i)
    return None


def _go_spec_kind(spec):
    t = spec.child_by_field_name("type")
    return t.type if t is not None else None


def _go_type_decl(kind):
    def pred(n):
        if n.type == "type_declaration":
            specs = [c for c in n.named_children if c.type in ("type_spec", "type_alias")]
            return len(specs) == 1 and _go_spec_kind(specs[0]) == kind
        if n.type in ("type_spec", "type_alias") and _go_spec_kind(n) == kind:
            p = n.parent
            specs = [c for c in p.named_children if c.type in ("type_spec", "type_alias")]
            return len(specs) > 1
        return False
    return pred


def _hs_is_fn_decl(n):
    if n.type == "function":
        return n.child_by_field_name("name") is not None
    if n.type == "bind":
        return n.parent is not None and n.parent.type in (
            "declarations", "class_declarations", "instance_declarations")
    return False


def _new_types(sel, lang):
    return _N[lang].get(sel, set())


def _new_literal_types(lang):
    s = set(_N[lang].get("_literal_extra", set()))
    for k in ("string_literal", "numeric_literal", "boolean_literal", "null_literal",
              "array_literal", "object_literal"):
        s |= _new_types(k, lang)
    return s


def _make_new(sel, lang):
    T = _N[lang]
    if sel == "literal":
        ts = _new_literal_types(lang)
        if lang == "haskell":
            return lambda n: n.is_named and (n.type in ts or (
                n.type == "constructor" and n.text in (b"True", b"False")))
        return lambda n: n.is_named and n.type in ts
    if sel == "boolean_literal" and lang == "haskell":
        return lambda n: n.type == "constructor" and n.text in (b"True", b"False")
    if sel == "expression":
        ts = _new_literal_types(lang) | T.get("_expr_extra", set())
        for k in ("assignment_expression", "call_expression", "member_expression",
                  "subscript_expression", "binary_expression", "unary_expression",
                  "conditional_expression"):
            ts |= _new_types(k, lang)
        if lang == "haskell":
            ts.discard("apply")
            ts |= {"conditional", "case", "infix", "negation"}

            def hexpr(n):
                if not n.is_named:
                    return False
                if n.type == "apply":
                    return not (n.parent is not None and n.parent.type == "apply"
                                and _field_of(n) == "function")
                return n.type in ts
            return hexpr
        return lambda n: n.is_named and n.type in ts
    if sel == "call_expression" and lang == "haskell":
        return lambda n: n.type == "apply" and not (
            n.parent is not None and n.parent.type == "apply"
            and _field_of(n) == "function")
    if sel == "statement":
        if lang == "haskell":
            return lambda n: n.is_named and _field_of(n) == "statement" and \
                n.parent is not None and n.parent.type in ("do", "mdo")
        if lang == "rust":
            ts = T["statement"]
            return lambda n: n.is_named and n.type in ts

        def stmt(n):
            if not n.is_named:
                return False
            t = n.type
            if t.endswith("_statement"):
                return True
            if lang == "java":
                return t == "local_variable_declaration"
            return t in ("var_declaration", "const_declaration", "short_var_declaration",
                         "type_declaration") and n.parent is not None and \
                n.parent.type in ("block", "statement_list")
        return stmt
    if sel == "operator":
        def op(n):
            if n.parent is None:
                return False
            if n.is_named and not (lang == "haskell" and n.type in (
                    "operator", "constructor_operator")):
                return False
            return _field_of(n) in ("operator", "operators")
        return op
    if sel == "argument":
        if lang == "haskell":
            return lambda n: n.is_named and n.parent is not None and \
                n.parent.type == "apply" and _field_of(n) == "argument"
        parent = "arguments" if lang == "rust" else "argument_list"
        return lambda n: n.is_named and "comment" not in n.type and \
            n.parent is not None and n.parent.type == parent
    if sel == "parameter":
        if lang == "haskell":
            return lambda n: n.is_named and n.parent is not None and \
                n.parent.type == "patterns" and n.parent.parent is not None and \
                n.parent.parent.type in ("function", "lambda")
        ts = T["parameter"]
        if lang == "rust":
            return lambda n: n.is_named and (n.type in ts or (
                n.parent is not None and n.parent.type == "closure_parameters"))
        if lang == "java":
            return lambda n: n.is_named and (n.type in ts or (
                n.type == "identifier" and n.parent is not None and
                (n.parent.type == "inferred_parameters" or
                 (n.parent.type == "lambda_expression" and
                  _field_of(n) == "parameters"))))
        return lambda n: n.type in ts
    if sel == "function_declaration":
        if lang == "haskell":
            return _hs_is_fn_decl
    if sel == "definition" and lang == "haskell":
        others = T["definition"] - {"function", "bind"}
        return lambda n: n.type in others or _hs_is_fn_decl(n)
    if sel == "method_declaration":
        if lang == "rust":
            return lambda n: n.type in ("function_item", "function_signature_item") and \
                n.parent is not None and n.parent.type == "declaration_list" and \
                n.parent.parent is not None and \
                n.parent.parent.type in ("impl_item", "trait_item")
        if lang == "haskell":
            return lambda n: n.type in ("function", "bind", "signature") and \
                n.parent is not None and \
                n.parent.type in ("class_declarations", "instance_declarations")
    if sel in ("interface_declaration", "struct_declaration") and lang == "go":
        return _go_type_decl("interface_type" if sel == "interface_declaration"
                             else "struct_type")
    if sel == "variable_declaration" and lang == "haskell":
        return lambda n: n.type == "bind" and n.parent is not None and \
            n.parent.type == "local_binds"
    if sel == "constant_declaration" and lang == "java":
        def jconst(n):
            if n.type == "constant_declaration":
                return True
            if n.type not in ("field_declaration", "local_variable_declaration"):
                return False
            for c in n.children:
                if c.type == "modifiers":
                    return any(m.type == "final" for m in c.children)
            return False
        return jconst
    if sel == "else_clause" and lang in ("java", "go"):
        return lambda n: n.is_named and n.parent is not None and \
            n.parent.type == "if_statement" and _field_of(n) == "alternative"
    if sel == "for_statement" and lang == "go":
        return lambda n: n.type == "for_statement" and any(
            c.type in ("for_clause", "range_clause") for c in n.children)
    if sel == "while_statement" and lang == "go":
        return lambda n: n.type == "for_statement" and not any(
            c.type in ("for_clause", "range_clause") for c in n.children)
    if sel in ("array_literal", "object_literal") and lang == "go":
        arr = {"slice_type", "array_type", "implicit_length_array_type"}

        def comp(n):
            if n.type != "composite_literal":
                return False
            t = n.child_by_field_name("type")
            is_arr = t is not None and t.type in arr
            return is_arr if sel == "array_literal" else not is_arr
        return comp
    if sel == "access_modifier" and lang == "java":
        return lambda n: not n.is_named and n.type in ("public", "private", "protected") \
            and n.parent is not None and n.parent.type == "modifiers"
    if sel == "type":
        if lang == "haskell":
            return lambda n: n.is_named and _field_of(n) == "type" and \
                n.parent is not None and n.parent.type in ("signature", "field")
        ts = T["type"]
        excl = _TYPE_DECL_PARENTS.get(lang, set())

        def typ(n):
            if not n.is_named or n.type not in ts:
                return False
            if n.type == "type_identifier" and n.parent is not None and \
                    n.parent.type in excl and _field_of(n) == "name":
                return False
            return True
        return typ
    if sel == "declaration":
        subs = [_make_new(s, lang) for s in
                ("variable_declaration", "constant_declaration", "function_declaration",
                 "class_declaration", "interface_declaration", "struct_declaration",
                 "enum_declaration", "type_declaration", "field_declaration",
                 "method_declaration")]
        subs = [s for s in subs if s is not None]
        return lambda n: any(s(n) for s in subs)
    ts = _new_types(sel, lang)
    if not ts:
        return None
    return lambda n: n.is_named and n.type in ts
