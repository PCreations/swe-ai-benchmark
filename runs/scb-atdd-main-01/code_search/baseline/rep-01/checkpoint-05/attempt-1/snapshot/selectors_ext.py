"""Selector mappings for Rust, Java, Go and Haskell tree-sitter grammars."""

COMMENTS = {"comment", "line_comment", "block_comment", "haddock"}
EMPTY = frozenset()


def _field_of(node):
    p = node.parent
    if p is None:
        return None
    for i, c in enumerate(p.children):
        if c == node:
            return p.field_name_for_child(i)
    return None


def _ptype(node):
    p = node.parent
    return p.type if p is not None else None


def _named_kids(node):
    return [c for c in node.named_children if c.type not in COMMENTS]


# ======================================================================= Rust
RUST_EXPR_EXTRA = {"compound_assignment_expr", "macro_invocation"}
RUST_ITEMS = {"function_item", "function_signature_item", "struct_item", "enum_item",
              "union_item", "trait_item", "impl_item", "type_item", "const_item",
              "static_item", "mod_item", "macro_definition"}

RUST = {
    "program": {"source_file"},
    "module": {"source_file", "mod_item"},
    "namespace": {"mod_item"},
    "import": {"use_declaration", "extern_crate_declaration"},
    "export": EMPTY,
    "declaration": RUST_ITEMS | {"let_declaration", "field_declaration",
                                 "associated_type"},
    "definition": {"function_item", "struct_item", "enum_item", "union_item", "trait_item",
                   "impl_item", "mod_item", "macro_definition"},
    "variable_declaration": {"let_declaration", "static_item"},
    "constant_declaration": {"const_item"},
    "type_declaration": {"type_item", "associated_type"},
    "function_declaration": {"function_item", "function_signature_item"},
    "class_declaration": EMPTY,
    "interface_declaration": {"trait_item"},
    "struct_declaration": {"struct_item"},
    "enum_declaration": {"enum_item"},
    "field_declaration": {"field_declaration"},
    "generic_type": {"generic_type"},
    "block": {"block"},
    "return_statement": {"return_expression"},
    "throw_statement": EMPTY,
    "break_statement": {"break_expression"},
    "continue_statement": {"continue_expression"},
    "if_statement": {"if_expression", "if_let_expression"},
    "else_clause": {"else_clause"},
    "switch_statement": {"match_expression"},
    "case_clause": {"match_arm"},
    "for_statement": {"for_expression"},
    "while_statement": {"while_expression", "while_let_expression", "loop_expression"},
    "do_while_statement": EMPTY,
    "try_statement": EMPTY,
    "catch_clause": EMPTY,
    "finally_clause": EMPTY,
    "assignment_expression": {"assignment_expression", "compound_assignment_expr"},
    "call_expression": {"call_expression"},
    "member_expression": {"field_expression"},
    "subscript_expression": {"index_expression"},
    "binary_expression": {"binary_expression"},
    "unary_expression": {"unary_expression", "reference_expression"},
    "conditional_expression": EMPTY,
    "string_literal": {"string_literal", "raw_string_literal"},
    "numeric_literal": {"integer_literal", "float_literal"},
    "boolean_literal": {"boolean_literal"},
    "null_literal": EMPTY,
    "array_literal": {"array_expression"},
    "object_literal": {"struct_expression"},
    "annotation": {"attribute_item", "inner_attribute_item"},
    "decorator": EMPTY,
    "attribute": {"attribute_item", "inner_attribute_item"},
    "access_modifier": {"visibility_modifier"},
    "identifier": {"identifier", "field_identifier", "shorthand_field_identifier"},
    "comment": {"line_comment", "block_comment"},
    "_literal_extra": {"char_literal"},
    "_types": {"primitive_type", "type_identifier", "generic_type", "reference_type",
               "pointer_type", "array_type", "tuple_type", "function_type",
               "scoped_type_identifier", "unit_type", "dynamic_type", "abstract_type",
               "never_type"},
}


def _rust(selector, node):
    t = node.type
    if not node.is_named:
        return None
    if selector == "method_declaration":
        if t not in ("function_item", "function_signature_item"):
            return False
        p = node.parent
        return p is not None and p.type == "declaration_list" and p.parent is not None \
            and p.parent.type in ("impl_item", "trait_item")
    if selector == "type":
        if t not in RUST["_types"]:
            return False
        if t == "type_identifier":
            pt = _ptype(node)
            if pt in ("generic_type", "scoped_type_identifier", "type_parameters",
                      "constrained_type_parameter", "type_parameter"):
                return False
            if _field_of(node) == "name":
                return False
        return True
    if selector == "parameter":
        return _ptype(node) in ("parameters", "closure_parameters") and t not in COMMENTS \
            and t != "attribute_item"
    if selector == "argument":
        return _ptype(node) == "arguments" and t not in COMMENTS
    if selector == "statement":
        if t in ("expression_statement", "let_declaration", "empty_statement"):
            return True
        return t in RUST_ITEMS and _ptype(node) == "block"
    if selector == "expression":
        return t.endswith("_expression") or t in RUST_EXPR_EXTRA
    return None


# ======================================================================= Java
JAVA_TYPE_DECLS = {"class_declaration", "interface_declaration", "enum_declaration",
                   "record_declaration", "annotation_type_declaration"}
JAVA = {
    "program": {"program"},
    "module": {"program", "module_declaration"},
    "namespace": {"package_declaration"},
    "import": {"import_declaration"},
    "export": {"exports_module_directive"},
    "declaration": JAVA_TYPE_DECLS | {"method_declaration", "constructor_declaration",
                                      "field_declaration", "local_variable_declaration",
                                      "constant_declaration",
                                      "annotation_type_element_declaration"},
    "variable_declaration": {"local_variable_declaration", "field_declaration"},
    "type_declaration": EMPTY,
    "function_declaration": {"method_declaration", "constructor_declaration"},
    "method_declaration": {"method_declaration", "constructor_declaration"},
    "class_declaration": {"class_declaration"},
    "interface_declaration": {"interface_declaration", "annotation_type_declaration"},
    "struct_declaration": EMPTY,
    "enum_declaration": {"enum_declaration"},
    "field_declaration": {"field_declaration", "constant_declaration"},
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
    "numeric_literal": {"decimal_integer_literal", "hex_integer_literal",
                        "octal_integer_literal", "binary_integer_literal",
                        "decimal_floating_point_literal", "hex_floating_point_literal"},
    "boolean_literal": {"true", "false"},
    "null_literal": {"null_literal"},
    "array_literal": {"array_initializer"},
    "object_literal": EMPTY,
    "annotation": {"annotation", "marker_annotation"},
    "decorator": EMPTY,
    "attribute": EMPTY,
    "identifier": {"identifier"},
    "comment": {"line_comment", "block_comment"},
    "_literal_extra": {"character_literal"},
    "_types": {"integral_type", "floating_point_type", "boolean_type", "void_type",
               "type_identifier", "generic_type", "array_type", "scoped_type_identifier"},
    "_expressions": {"assignment_expression", "binary_expression", "unary_expression",
                     "update_expression", "ternary_expression", "method_invocation",
                     "field_access", "array_access", "object_creation_expression",
                     "array_creation_expression", "lambda_expression", "cast_expression",
                     "instanceof_expression", "parenthesized_expression",
                     "method_reference", "switch_expression"},
}


def _java_has_modifier(node, words):
    for c in node.children:
        if c.type == "modifiers":
            for m in c.children:
                if m.type in words:
                    return True
    return False


def _java(selector, node):
    t = node.type
    if selector == "access_modifier":
        return (not node.is_named) and t in ("public", "private", "protected") \
            and _ptype(node) == "modifiers"
    if not node.is_named:
        return None
    if selector == "definition":
        if t in JAVA_TYPE_DECLS or t == "constructor_declaration":
            return True
        return t == "method_declaration" and node.child_by_field_name("body") is not None
    if selector == "constant_declaration":
        if t == "constant_declaration":
            return True
        return t in ("local_variable_declaration", "field_declaration") \
            and _java_has_modifier(node, ("final",))
    if selector == "type":
        if t not in JAVA["_types"]:
            return False
        if t == "type_identifier" and _ptype(node) in (
                "generic_type", "scoped_type_identifier", "type_parameter"):
            return False
        return True
    if selector == "parameter":
        return _ptype(node) in ("formal_parameters", "inferred_parameters") \
            and t not in COMMENTS
    if selector == "argument":
        return _ptype(node) == "argument_list" and t not in COMMENTS
    if selector == "else_clause":
        return _field_of(node) == "alternative" and _ptype(node) == "if_statement"
    if selector == "statement":
        if t == "block":
            return False
        if t.endswith("_statement"):
            return True
        if t == "local_variable_declaration":
            return True
        return t == "switch_expression" and _ptype(node) in (
            "block", "switch_block_statement_group", "constructor_body")
    if selector == "expression":
        return t in JAVA["_expressions"]
    return None


# ========================================================================= Go
GO = {
    "program": {"source_file"},
    "module": {"source_file"},
    "namespace": {"package_clause"},
    "import": {"import_declaration"},
    "export": EMPTY,
    "declaration": {"function_declaration", "method_declaration", "type_declaration",
                    "const_declaration", "var_declaration", "short_var_declaration",
                    "field_declaration"},
    "definition": {"function_declaration", "method_declaration", "type_declaration"},
    "variable_declaration": {"var_declaration", "short_var_declaration"},
    "constant_declaration": {"const_declaration"},
    "type_declaration": {"type_declaration"},
    "function_declaration": {"function_declaration", "method_declaration"},
    "method_declaration": {"method_declaration", "method_elem", "method_spec"},
    "class_declaration": EMPTY,
    "enum_declaration": EMPTY,
    "field_declaration": {"field_declaration"},
    "generic_type": {"generic_type"},
    "block": {"block"},
    "return_statement": {"return_statement"},
    "throw_statement": EMPTY,
    "break_statement": {"break_statement"},
    "continue_statement": {"continue_statement"},
    "if_statement": {"if_statement"},
    "switch_statement": {"expression_switch_statement", "type_switch_statement",
                         "select_statement"},
    "case_clause": {"expression_case", "default_case", "type_case", "communication_case"},
    "for_statement": {"for_statement"},
    "while_statement": EMPTY,
    "do_while_statement": EMPTY,
    "try_statement": EMPTY,
    "catch_clause": EMPTY,
    "finally_clause": EMPTY,
    "assignment_expression": {"assignment_statement"},
    "member_expression": {"selector_expression"},
    "subscript_expression": {"index_expression"},
    "binary_expression": {"binary_expression"},
    "unary_expression": {"unary_expression"},
    "conditional_expression": EMPTY,
    "string_literal": {"interpreted_string_literal", "raw_string_literal"},
    "numeric_literal": {"int_literal", "float_literal", "imaginary_literal"},
    "boolean_literal": {"true", "false"},
    "null_literal": {"nil"},
    "annotation": EMPTY,
    "decorator": EMPTY,
    "attribute": EMPTY,
    "access_modifier": EMPTY,
    "identifier": {"identifier", "field_identifier", "package_identifier"},
    "comment": {"comment"},
    "_literal_extra": {"rune_literal"},
    "_types": {"type_identifier", "qualified_type", "pointer_type", "slice_type",
               "array_type", "map_type", "channel_type", "function_type", "generic_type"},
    "_expressions": {"call_expression", "selector_expression", "index_expression",
                     "slice_expression", "binary_expression", "unary_expression",
                     "type_assertion_expression", "type_conversion_expression",
                     "parenthesized_expression", "func_literal", "composite_literal"},
}


def _go_spec_kind(spec):
    if spec.type != "type_spec":
        return None
    ty = spec.child_by_field_name("type")
    return ty.type if ty is not None else None


def _go_type_decl(node, kind):
    t = node.type
    if t == "type_declaration":
        specs = [c for c in node.named_children if c.type in ("type_spec", "type_alias")]
        return len(specs) == 1 and _go_spec_kind(specs[0]) == kind
    if t == "type_spec" and _go_spec_kind(node) == kind:
        p = node.parent
        specs = [c for c in p.named_children if c.type in ("type_spec", "type_alias")]
        return len(specs) > 1
    return False


def _go_composite_kind(node):
    ty = node.child_by_field_name("type")
    return ty.type if ty is not None else None


def _go(selector, node):
    t = node.type
    if not node.is_named:
        return None
    if selector == "interface_declaration":
        return _go_type_decl(node, "interface_type")
    if selector == "struct_declaration":
        return _go_type_decl(node, "struct_type")
    if selector == "type":
        if t not in GO["_types"]:
            return False
        if t == "type_identifier":
            if _ptype(node) in ("qualified_type", "generic_type"):
                return False
            if _field_of(node) == "name" and _ptype(node) in ("type_spec", "type_alias",
                                                               "type_parameter_declaration"):
                return False
        return True
    if selector == "parameter":
        if t not in ("parameter_declaration", "variadic_parameter_declaration"):
            return False
        p = node.parent
        return p is not None and p.type == "parameter_list" and _field_of(p) != "result"
    if selector == "argument":
        return _ptype(node) == "argument_list" and t not in COMMENTS
    if selector == "else_clause":
        return _field_of(node) == "alternative" and _ptype(node) == "if_statement"
    if selector == "statement":
        if t.endswith("_statement"):
            return True
        if t == "short_var_declaration":
            return True
        return t in ("var_declaration", "const_declaration", "type_declaration") \
            and _ptype(node) == "block"
    if selector == "call_expression":
        if t == "call_expression":
            return True
        if t == "type_conversion_expression":
            ty = node.child_by_field_name("type")
            return ty is not None and ty.type in ("qualified_type", "type_identifier")
        return False
    if selector == "array_literal":
        return t == "composite_literal" and _go_composite_kind(node) in (
            "slice_type", "array_type", "implicit_length_array_type")
    if selector == "object_literal":
        return t == "composite_literal" and _go_composite_kind(node) not in (
            "slice_type", "array_type", "implicit_length_array_type")
    if selector == "expression":
        return t in GO["_expressions"]
    if selector == "literal":
        return t in ("interpreted_string_literal", "raw_string_literal", "int_literal",
                     "float_literal", "imaginary_literal", "true", "false", "nil",
                     "rune_literal", "composite_literal")
    return None


# ==================================================================== Haskell
HS_DECLS = {"function", "bind", "signature", "data_type", "newtype", "type_synomym",
            "class", "instance", "type_family", "data_family", "type_instance",
            "foreign_import", "foreign_export", "deriving_instance", "pattern_synonym",
            "kind_signature", "fixity"}
HS_DECL_PARENTS = {"declarations", "class_declarations", "instance_declarations",
                   "local_binds"}
HS_TYPE_NODES = {"name", "function", "apply", "list", "tuple", "parens", "variable",
                 "qualified", "unit", "strict_field", "forall", "context", "infix",
                 "promoted", "lazy_field"}
HS_EXPR_NODES = {"apply", "infix", "conditional", "case", "lambda", "let_in", "do",
                 "parens", "tuple", "list", "negation", "left_section", "right_section",
                 "list_comprehension", "record", "projection", "arithmetic_sequence",
                 "lambda_case", "multi_way_if", "quasiquote", "typed_quote"}

HASKELL = {
    "program": {"haskell"},
    "module": {"haskell"},
    "namespace": EMPTY,
    "import": {"import"},
    "export": {"export"},
    "constant_declaration": EMPTY,
    "type_declaration": {"type_synomym", "data_type", "newtype", "type_family"},
    "class_declaration": {"class"},
    "interface_declaration": EMPTY,
    "struct_declaration": EMPTY,
    "enum_declaration": EMPTY,
    "field_declaration": {"field"},
    "block": {"do"},
    "return_statement": EMPTY,
    "throw_statement": EMPTY,
    "break_statement": EMPTY,
    "continue_statement": EMPTY,
    "if_statement": {"conditional"},
    "else_clause": EMPTY,
    "switch_statement": {"case"},
    "case_clause": {"alternative"},
    "for_statement": EMPTY,
    "while_statement": EMPTY,
    "do_while_statement": EMPTY,
    "try_statement": EMPTY,
    "catch_clause": EMPTY,
    "finally_clause": EMPTY,
    "assignment_expression": EMPTY,
    "subscript_expression": EMPTY,
    "conditional_expression": {"conditional"},
    "string_literal": {"string"},
    "numeric_literal": {"integer", "float"},
    "null_literal": EMPTY,
    "object_literal": EMPTY,
    "annotation": EMPTY,
    "decorator": EMPTY,
    "attribute": EMPTY,
    "access_modifier": EMPTY,
    "comment": {"comment", "haddock"},
}


def _hs_is_decl_node(node):
    """`function` / `apply` etc. are also used for types; check declaration context."""
    return node.type in HS_DECLS and _ptype(node) in HS_DECL_PARENTS


def _hs_type_root(node):
    p = node.parent
    if p is None:
        return False
    f = _field_of(node)
    pt = p.type
    if pt == "signature" and f == "type":
        return True
    if pt in ("type_synomym", "field", "newtype_constructor", "type_family") and f == "type":
        return True
    if pt in ("field",) and f is not None and f != "name":
        return True
    if pt == "prefix" and f == "field":
        return True
    if pt in ("class", "instance") and f in ("context", "type_patterns", "patterns"):
        return True
    return False


def _hs_in_type(node):
    cur = node
    while cur is not None and cur.parent is not None:
        if _hs_type_root(cur):
            return True
        if _hs_is_decl_node(cur) or cur.type in ("match", "exp", "patterns"):
            return False
        cur = cur.parent
    return False


def _hs_in_expr(node):
    cur = node
    while cur is not None and cur.parent is not None:
        if _hs_type_root(cur):
            return False
        p = cur.parent
        f = _field_of(cur)
        if p.type == "patterns" or f in ("pattern", "patterns", "name"):
            return False
        if p.type in ("match", "bind", "let_in", "lambda", "conditional", "case",
                      "alternative", "guards") and f in (
                "expression", "condition", "then", "else", "body"):
            return True
        if p.type in ("exp", "guards", "list", "tuple", "infix", "apply", "parens"):
            cur = p
            continue
        if _hs_is_decl_node(p):
            return False
        cur = p
    return False


def _hs_apply_head(node):
    """True for an `apply` that is not the function part of an enclosing apply."""
    p = node.parent
    return not (p is not None and p.type == "apply" and _field_of(node) == "function")


def _haskell(selector, node):
    t = node.type
    if selector == "operator":
        if t in ("operator", "constructor_operator") and _ptype(node) in (
                "infix", "left_section", "right_section"):
            return True
        return None
    if not node.is_named:
        return None
    if selector == "declaration":
        return _hs_is_decl_node(node)
    if selector == "field_declaration":
        return t == "field" and _ptype(node) == "fields"
    if selector == "definition":
        return t in ("function", "bind", "data_type", "newtype", "class", "instance",
                     "type_synomym") and _ptype(node) in HS_DECL_PARENTS
    if selector == "variable_declaration":
        return t == "bind" and (_ptype(node) in HS_DECL_PARENTS or _ptype(node) == "do"
                                or _ptype(node) == "let")
    if selector == "function_declaration":
        return t == "function" and _ptype(node) in HS_DECL_PARENTS
    if selector == "method_declaration":
        return t in ("function", "bind", "signature") and _ptype(node) in (
            "class_declarations", "instance_declarations")
    if selector == "type":
        return t in HS_TYPE_NODES and _hs_in_type(node)
    if selector == "generic_type":
        return t == "apply" and _hs_in_type(node) and _hs_apply_head(node)
    if selector == "parameter":
        return _ptype(node) == "patterns" and t not in COMMENTS
    if selector == "argument":
        return _ptype(node) == "apply" and _field_of(node) == "argument" \
            and not _hs_in_type(node)
    if selector == "statement":
        return _ptype(node) == "do" and _field_of(node) == "statement"
    if selector == "call_expression":
        return t == "apply" and _hs_apply_head(node) and not _hs_in_type(node)
    if selector == "member_expression":
        return t in ("projection", "qualified") and _hs_in_expr(node)
    if selector == "binary_expression":
        return t == "infix" and not _hs_in_type(node)
    if selector == "unary_expression":
        return t == "negation"
    if selector == "boolean_literal":
        return t == "constructor" and node.text in (b"True", b"False")
    if selector == "array_literal":
        return t == "list" and _hs_in_expr(node)
    if selector == "literal":
        if t in ("string", "integer", "float", "char"):
            return True
        if t == "constructor" and node.text in (b"True", b"False"):
            return True
        return t == "list" and _hs_in_expr(node)
    if selector == "expression":
        if t not in HS_EXPR_NODES:
            return False
        if t == "apply" and not _hs_apply_head(node):
            return False
        return _hs_in_expr(node)
    if selector == "identifier":
        return t == "variable"
    return None


TABLES = {"rust": RUST, "java": JAVA, "go": GO, "haskell": HASKELL}
FUNCS = {"rust": _rust, "java": _java, "go": _go, "haskell": _haskell}


def _is_operator(node):
    if node.is_named:
        return False
    p = node.parent
    if p is None:
        return False
    return _field_of(node) in ("operator", "operators")


def matches(selector, node, lang):
    r = FUNCS[lang](selector, node)
    if r is not None:
        return r
    if selector == "operator":
        return _is_operator(node)
    if not node.is_named:
        return False
    table = TABLES[lang]
    t = node.type
    if selector == "literal":
        lits = set(table.get("_literal_extra", ()))
        for k in ("string_literal", "numeric_literal", "boolean_literal", "null_literal",
                  "array_literal", "object_literal"):
            lits |= set(table.get(k, ()))
        return t in lits
    if selector == "expression":
        return t in table.get("_expressions", ())
    return t in table.get(selector, EMPTY)
