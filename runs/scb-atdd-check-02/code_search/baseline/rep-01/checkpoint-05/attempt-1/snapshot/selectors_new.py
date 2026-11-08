"""Selector mappings for Rust, Java, Go and Haskell tree-sitter grammars."""

NEW_ROOTS = {"rust": "source_file", "java": "program", "go": "source_file",
             "haskell": "haskell"}
NEW_LANGS = set(NEW_ROOTS)

_STR = {"rust": {"string_literal", "raw_string_literal", "char_literal"},
        "java": {"string_literal", "character_literal"},
        "go": {"interpreted_string_literal", "raw_string_literal", "rune_literal"},
        "haskell": {"string", "char"}}
_NUM = {"rust": {"integer_literal", "float_literal"},
        "java": {"decimal_integer_literal", "hex_integer_literal", "octal_integer_literal",
                 "binary_integer_literal", "decimal_floating_point_literal",
                 "hex_floating_point_literal"},
        "go": {"int_literal", "float_literal", "imaginary_literal"},
        "haskell": {"integer", "float"}}
_BOOL = {"rust": {"boolean_literal"}, "java": {"true", "false"}, "go": {"true", "false"}}
_NULL = {"java": {"null_literal"}, "go": {"nil"}}
_COMMENT = {"rust": {"line_comment", "block_comment"},
            "java": {"line_comment", "block_comment"},
            "go": {"comment"}, "haskell": {"comment", "haddock"}}

T = {
    "namespace": {"rust": {"mod_item"}, "java": {"package_declaration", "module_declaration"},
                  "go": {"package_clause"}, "haskell": {"header"}},
    "import": {"rust": {"use_declaration", "extern_crate_declaration"},
               "java": {"import_declaration"}, "go": {"import_declaration"},
               "haskell": {"import"}},
    "export": {"haskell": {"export", "module_export"}},
    "type_declaration": {"rust": {"type_item"}, "go": {"type_declaration"},
                         "haskell": {"type_synomym", "type_family", "type_instance",
                                     "data_family"}},
    "class_declaration": {"java": {"class_declaration", "record_declaration"},
                          "haskell": {"class"}},
    "enum_declaration": {"rust": {"enum_item"}, "java": {"enum_declaration"},
                         "haskell": {"data_type"}},
    "field_declaration": {"rust": {"field_declaration"}, "java": {"field_declaration"},
                          "go": {"field_declaration"}, "haskell": {"field"}},
    "generic_type": {"rust": {"generic_type"}, "java": {"generic_type"},
                     "go": {"generic_type"}},
    "block": {"rust": {"block"}, "java": {"block", "constructor_body"}, "go": {"block"}},
    "return_statement": {"rust": {"return_expression"}, "java": {"return_statement"},
                         "go": {"return_statement"}},
    "throw_statement": {"java": {"throw_statement"}},
    "break_statement": {"rust": {"break_expression"}, "java": {"break_statement"},
                        "go": {"break_statement"}},
    "continue_statement": {"rust": {"continue_expression"}, "java": {"continue_statement"},
                           "go": {"continue_statement"}},
    "if_statement": {"rust": {"if_expression"}, "java": {"if_statement"},
                     "go": {"if_statement"}, "haskell": {"conditional", "multi_way_if"}},
    "switch_statement": {"rust": {"match_expression"},
                         "java": {"switch_expression"},
                         "go": {"expression_switch_statement", "type_switch_statement",
                                "select_statement"},
                         "haskell": {"case", "lambda_case"}},
    "case_clause": {"rust": {"match_arm"},
                    "java": {"switch_block_statement_group", "switch_rule"},
                    "go": {"expression_case", "default_case", "type_case",
                           "communication_case"},
                    "haskell": {"alternative"}},
    "for_statement": {"rust": {"for_expression"},
                      "java": {"for_statement", "enhanced_for_statement"},
                      "go": {"for_statement"}},
    "while_statement": {"rust": {"while_expression", "loop_expression"},
                        "java": {"while_statement"}},
    "do_while_statement": {"java": {"do_statement"}},
    "try_statement": {"rust": {"try_block"},
                      "java": {"try_statement", "try_with_resources_statement"}},
    "catch_clause": {"java": {"catch_clause"}},
    "finally_clause": {"java": {"finally_clause"}},
    "assignment_expression": {"rust": {"assignment_expression", "compound_assignment_expr"},
                              "java": {"assignment_expression"},
                              "go": {"assignment_statement"}},
    "member_expression": {"rust": {"field_expression"}, "java": {"field_access"},
                          "go": {"selector_expression"}, "haskell": {"projection"}},
    "subscript_expression": {"rust": {"index_expression"}, "java": {"array_access"},
                             "go": {"index_expression"}},
    "binary_expression": {"rust": {"binary_expression"},
                          "java": {"binary_expression", "instanceof_expression"},
                          "go": {"binary_expression"}, "haskell": {"infix"}},
    "unary_expression": {"rust": {"unary_expression", "reference_expression"},
                         "java": {"unary_expression", "update_expression"},
                         "go": {"unary_expression", "inc_statement", "dec_statement"},
                         "haskell": {"negation"}},
    "conditional_expression": {"java": {"ternary_expression"},
                               "haskell": {"conditional"}},
    "string_literal": _STR,
    "numeric_literal": _NUM,
    "null_literal": _NULL,
    "annotation": {"java": {"annotation", "marker_annotation"}},
    "attribute": {"rust": {"attribute_item", "inner_attribute_item"}},
    "decorator": {},
    "comment": _COMMENT,
    "identifier": {"rust": {"identifier", "field_identifier", "shorthand_field_identifier"},
                   "java": {"identifier"},
                   "go": {"identifier", "field_identifier", "package_identifier"},
                   "haskell": {"variable"}},
}

_TYPES = {
    "rust": {"primitive_type", "type_identifier", "generic_type", "reference_type",
             "pointer_type", "array_type", "tuple_type", "scoped_type_identifier",
             "function_type", "unit_type", "dynamic_type", "abstract_type", "never_type",
             "bounded_type", "qualified_type"},
    "java": {"integral_type", "floating_point_type", "boolean_type", "void_type",
             "type_identifier", "generic_type", "array_type", "scoped_type_identifier",
             "annotated_type"},
    "go": {"type_identifier", "pointer_type", "slice_type", "array_type", "map_type",
           "channel_type", "function_type", "struct_type", "interface_type", "qualified_type",
           "generic_type", "parenthesized_type", "negated_type", "implicit_length_array_type"},
}

_EXPR_EXTRA = {
    "rust": {"macro_invocation", "compound_assignment_expr", "closure_expression"},
    "java": {"method_invocation", "field_access", "array_access",
             "object_creation_expression", "array_creation_expression", "method_reference",
             "class_literal"},
    "go": {"func_literal", "composite_literal"},
    "haskell": {"apply", "infix", "lambda", "conditional", "case", "do", "let_in",
                "list_comprehension", "negation", "left_section", "right_section",
                "lambda_case", "multi_way_if", "record", "projection", "tuple", "list"},
}

_OP_PARENTS = {
    "rust": {"binary_expression", "unary_expression", "assignment_expression",
             "compound_assignment_expr", "reference_expression", "range_expression"},
    "java": {"binary_expression", "unary_expression", "update_expression",
             "assignment_expression", "ternary_expression", "instanceof_expression"},
    "go": {"binary_expression", "unary_expression", "assignment_statement",
           "short_var_declaration", "inc_statement", "dec_statement"},
}
_PUNCT = {"(", ")", "[", "]", "{", "}", ",", ";", ":"}
_HS_DECL_PARENTS = {"declarations", "class_declarations", "instance_declarations",
                    "local_binds"}


def _field(node):
    p = node.parent
    if p is None:
        return None
    for i, c in enumerate(p.children):
        if c.id == node.id:
            return p.field_name_for_child(i)
    return None


def _go_type_spec_kind(node):
    if node.type != "type_spec":
        return None
    t = node.child_by_field_name("type")
    return t.type if t is not None else None


def _java_has_modifier(node, word):
    for c in node.children:
        if c.type == "modifiers":
            return any(m.type == word for m in c.children)
    return False


def _rust_in_impl(node):
    p = node.parent
    return p is not None and p.type == "declaration_list" and p.parent is not None \
        and p.parent.type in ("impl_item", "trait_item")


def _hs_top_decl(node):
    p = node.parent
    return p is not None and p.type in _HS_DECL_PARENTS


def _is_outer_apply(node):
    p = node.parent
    return not (p is not None and p.type == "apply" and _field(node) == "function")


def node_matches(sel, node, lang):
    t = node.type
    if sel in ("program", "module"):
        return node.parent is None and t == NEW_ROOTS[lang]
    if not node.is_named and sel not in ("operator", "boolean_literal", "null_literal",
                                         "access_modifier"):
        return False
    if sel in T:
        return t in T[sel].get(lang, ()) and (node.is_named or sel in (
            "null_literal",))
    if sel == "boolean_literal":
        if lang == "haskell":
            return t == "constructor" and node.text in (b"True", b"False")
        return t in _BOOL.get(lang, ()) and (node.is_named or lang in ("java", "go"))
    if sel == "literal":
        if lang == "haskell" and t == "constructor" and node.text in (b"True", b"False"):
            return True
        for k in ("string_literal", "numeric_literal", "boolean_literal", "null_literal",
                  "array_literal", "object_literal"):
            if node_matches(k, node, lang):
                return True
        return False
    if sel == "array_literal":
        if lang == "rust":
            return t == "array_expression"
        if lang == "java":
            return t == "array_initializer"
        if lang == "go":
            if t != "composite_literal":
                return False
            ty = node.child_by_field_name("type")
            return ty is not None and ty.type in ("slice_type", "array_type",
                                                  "implicit_length_array_type")
        if lang == "haskell":
            return t == "list"
        return False
    if sel == "object_literal":
        if lang == "rust":
            return t == "struct_expression"
        if lang == "go":
            if t != "composite_literal":
                return False
            ty = node.child_by_field_name("type")
            return ty is None or ty.type not in ("slice_type", "array_type",
                                                 "implicit_length_array_type")
        if lang == "haskell":
            return t == "record"
        return False
    if sel == "type":
        if lang == "haskell":
            p = node.parent
            return p is not None and p.type in ("signature", "type_synomym", "field") \
                and _field(node) == "type"
        if t not in _TYPES.get(lang, ()):
            return False
        if _field(node) == "name" and node.parent.type in (
                "struct_item", "enum_item", "union_item", "trait_item", "type_item",
                "type_spec", "type_alias", "class_declaration", "interface_declaration",
                "enum_declaration", "record_declaration"):
            return False
        return True
    if sel == "else_clause":
        if lang == "rust":
            return t == "else_clause"
        if lang in ("java", "go"):
            return node.parent is not None and node.parent.type == "if_statement" \
                and _field(node) == "alternative"
        return False
    if sel == "call_expression":
        if lang == "rust":
            return t in ("call_expression", "macro_invocation")
        if lang == "java":
            return t in ("method_invocation", "explicit_constructor_invocation")
        if lang == "go":
            return t == "call_expression"
        if lang == "haskell":
            return t == "apply" and _is_outer_apply(node)
        return False
    if sel == "statement":
        if t.endswith("_statement"):
            return True
        if lang == "rust":
            return t in ("expression_statement", "let_declaration", "empty_statement")
        if lang == "java":
            return t in ("local_variable_declaration",)
        if lang == "go":
            return t in ("short_var_declaration", "var_declaration", "const_declaration") \
                and node.parent is not None and node.parent.type in (
                    "block", "statement_list")
        if lang == "haskell":
            p = node.parent
            return p is not None and p.type == "do" and t in (
                "exp", "bind", "let", "rec") or (p is not None and p.type == "do"
                                                  and node.is_named and t != "comment")
        return False
    if sel == "expression":
        if t.endswith("_expression") and t != "parenthesized_expression":
            return True
        if lang == "haskell" and t == "apply":
            return _is_outer_apply(node)
        return t in _EXPR_EXTRA.get(lang, ())
    if sel == "function_declaration":
        if lang == "rust":
            return t in ("function_item", "function_signature_item")
        if lang == "java":
            return t in ("method_declaration", "constructor_declaration")
        if lang == "go":
            return t == "function_declaration"
        if lang == "haskell":
            return t in ("function", "bind") and _hs_top_decl(node) \
                and (t == "function" or node.parent.type != "local_binds")
        return False
    if sel == "method_declaration":
        if lang == "rust":
            return t in ("function_item", "function_signature_item") and _rust_in_impl(node)
        if lang == "java":
            return t in ("method_declaration", "constructor_declaration",
                         "compact_constructor_declaration")
        if lang == "go":
            return t in ("method_declaration", "method_elem")
        if lang == "haskell":
            p = node.parent
            return t in ("function", "bind", "signature") and p is not None \
                and p.type in ("class_declarations", "instance_declarations")
        return False
    if sel == "class_declaration":
        return False
    if sel == "interface_declaration":
        if lang == "rust":
            return t == "trait_item"
        if lang == "java":
            return t in ("interface_declaration", "annotation_type_declaration")
        if lang == "go":
            return _go_type_spec_kind(node) == "interface_type"
        return False
    if sel == "struct_declaration":
        if lang == "rust":
            return t in ("struct_item", "union_item")
        if lang == "go":
            return _go_type_spec_kind(node) == "struct_type"
        if lang == "haskell":
            return t in ("newtype",)
        return False
    if sel == "declaration":
        if lang == "rust":
            return t in ("function_item", "function_signature_item", "struct_item",
                         "enum_item", "union_item", "trait_item", "impl_item", "type_item",
                         "const_item", "static_item", "mod_item", "let_declaration",
                         "macro_definition", "field_declaration", "foreign_mod_item")
        if lang == "java":
            return t in ("class_declaration", "interface_declaration", "enum_declaration",
                         "record_declaration", "annotation_type_declaration",
                         "method_declaration", "constructor_declaration",
                         "field_declaration", "local_variable_declaration",
                         "constant_declaration")
        if lang == "go":
            return t in ("function_declaration", "method_declaration", "type_declaration",
                         "var_declaration", "const_declaration", "short_var_declaration")
        if lang == "haskell":
            return _hs_top_decl(node) and node.is_named and t not in ("comment", "haddock")
        return False
    if sel == "definition":
        if lang == "rust":
            if t == "mod_item":
                return node.child_by_field_name("body") is not None
            return t in ("function_item", "struct_item", "enum_item", "union_item",
                         "trait_item", "impl_item", "macro_definition")
        if lang == "java":
            if t == "method_declaration":
                return node.child_by_field_name("body") is not None
            return t in ("class_declaration", "interface_declaration", "enum_declaration",
                         "record_declaration", "annotation_type_declaration",
                         "constructor_declaration")
        if lang == "go":
            if t == "function_declaration":
                return node.child_by_field_name("body") is not None
            return t in ("method_declaration", "type_spec")
        if lang == "haskell":
            return t in ("function", "bind", "data_type", "newtype", "class", "instance") \
                and _hs_top_decl(node) or t in ("data_type", "newtype", "class", "instance")
        return False
    if sel == "variable_declaration":
        if lang == "rust":
            return t == "let_declaration" or (t == "static_item")
        if lang == "java":
            return t in ("local_variable_declaration", "field_declaration")
        if lang == "go":
            return t in ("var_declaration", "short_var_declaration")
        if lang == "haskell":
            return t == "bind" and _hs_top_decl(node)
        return False
    if sel == "constant_declaration":
        if lang == "rust":
            return t == "const_item"
        if lang == "java":
            if t == "constant_declaration":
                return True
            return t in ("field_declaration", "local_variable_declaration") \
                and _java_has_modifier(node, "final")
        if lang == "go":
            return t == "const_declaration"
        return False
    if sel == "parameter":
        p = node.parent
        if p is None or t in _COMMENT.get(lang, ()):
            return False
        if lang == "rust":
            if t in ("parameter", "self_parameter", "variadic_parameter"):
                return True
            return p.type == "closure_parameters"
        if lang == "java":
            if t in ("formal_parameter", "spread_parameter", "receiver_parameter",
                     "catch_formal_parameter"):
                return True
            if p.type == "inferred_parameters":
                return True
            return p.type == "lambda_expression" and _field(node) == "parameters" \
                and t == "identifier"
        if lang == "go":
            return t in ("parameter_declaration", "variadic_parameter_declaration") \
                and _field(p) == "parameters"
        if lang == "haskell":
            return p.type == "patterns" and p.parent is not None \
                and p.parent.type in ("function", "lambda")
        return False
    if sel == "argument":
        p = node.parent
        if p is None or t in _COMMENT.get(lang, ()):
            return False
        if lang == "rust":
            return p.type == "arguments"
        if lang in ("java", "go"):
            return p.type == "argument_list"
        if lang == "haskell":
            return p.type == "apply" and _field(node) == "argument"
        return False
    if sel == "access_modifier":
        if lang == "rust":
            return t == "visibility_modifier"
        if lang == "java":
            return not node.is_named and node.parent is not None \
                and node.parent.type == "modifiers" \
                and t in ("public", "private", "protected")
        return False
    if sel == "operator":
        if lang == "haskell":
            return t == "operator" and node.is_named
        p = node.parent
        if node.is_named or p is None or p.type not in _OP_PARENTS.get(lang, ()):
            return False
        return t not in _PUNCT
    return False


def node_span(sel, node, lang):
    start, end = node.start_byte, node.end_byte
    if sel == "else_clause" and lang in ("java", "go"):
        prev = node.prev_sibling
        if prev is not None and prev.type == "else":
            start = prev.start_byte
    return start, end
