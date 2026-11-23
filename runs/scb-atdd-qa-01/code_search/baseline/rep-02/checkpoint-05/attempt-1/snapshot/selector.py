"""Selector rules: match AST nodes by generic (language independent) type."""
from pattern_match import get_parser

ALLOWED_SELECTORS = [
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
ALLOWED_SET = set(ALLOWED_SELECTORS)

# Simple node-type mappings: selector -> {lang: set(tree-sitter types)}
SIMPLE = {
    "program": {"python": {"module"}, "javascript": {"program"},
                "cpp": {"translation_unit"}},
    "namespace": {"cpp": {"namespace_definition"}},
    "import": {"python": {"import_statement", "import_from_statement",
                          "future_import_statement"},
               "javascript": {"import_statement"},
               "cpp": {"preproc_include"}},
    "export": {"javascript": {"export_statement"}},
    "type_declaration": {"python": {"type_alias_statement"},
                         "cpp": {"type_definition", "alias_declaration"}},
    "type": {"python": {"type"}},
    "generic_type": {"python": {"generic_type"}, "cpp": {"template_type"}},
    "block": {"python": {"block"}, "javascript": {"statement_block"},
              "cpp": {"compound_statement"}},
    "return_statement": {"python": {"return_statement"},
                         "javascript": {"return_statement"},
                         "cpp": {"return_statement", "co_return_statement"}},
    "throw_statement": {"python": {"raise_statement"},
                        "javascript": {"throw_statement"},
                        "cpp": {"throw_statement"}},
    "break_statement": {l: {"break_statement"} for l in ("python", "javascript", "cpp")},
    "continue_statement": {l: {"continue_statement"}
                           for l in ("python", "javascript", "cpp")},
    "if_statement": {l: {"if_statement"} for l in ("python", "javascript", "cpp")},
    "else_clause": {l: {"else_clause"} for l in ("python", "javascript", "cpp")},
    "switch_statement": {"python": {"match_statement"},
                         "javascript": {"switch_statement"},
                         "cpp": {"switch_statement"}},
    "case_clause": {"python": {"case_clause"},
                    "javascript": {"switch_case", "switch_default"},
                    "cpp": {"case_statement"}},
    "for_statement": {"python": {"for_statement"},
                      "javascript": {"for_statement", "for_in_statement"},
                      "cpp": {"for_statement", "for_range_loop"}},
    "while_statement": {l: {"while_statement"} for l in ("python", "javascript", "cpp")},
    "do_while_statement": {"javascript": {"do_statement"}, "cpp": {"do_statement"}},
    "try_statement": {"python": {"try_statement"}, "javascript": {"try_statement"},
                      "cpp": {"try_statement", "seh_try_statement"}},
    "catch_clause": {"python": {"except_clause", "except_group_clause"},
                     "javascript": {"catch_clause"},
                     "cpp": {"catch_clause", "seh_except_clause"}},
    "finally_clause": {"python": {"finally_clause"}, "javascript": {"finally_clause"},
                       "cpp": {"seh_finally_clause"}},
    "assignment_expression": {
        "python": {"assignment", "augmented_assignment", "named_expression"},
        "javascript": {"assignment_expression", "augmented_assignment_expression"},
        "cpp": {"assignment_expression"}},
    "call_expression": {"python": {"call"},
                        "javascript": {"call_expression", "new_expression"},
                        "cpp": {"call_expression"}},
    "member_expression": {"python": {"attribute"}, "javascript": {"member_expression"},
                          "cpp": {"field_expression"}},
    "subscript_expression": {"python": {"subscript"},
                             "javascript": {"subscript_expression"},
                             "cpp": {"subscript_expression"}},
    "binary_expression": {
        "python": {"binary_operator", "boolean_operator", "comparison_operator"},
        "javascript": {"binary_expression"}, "cpp": {"binary_expression"}},
    "unary_expression": {"python": {"unary_operator", "not_operator"},
                         "javascript": {"unary_expression", "update_expression"},
                         "cpp": {"unary_expression", "update_expression",
                                 "pointer_expression"}},
    "conditional_expression": {"python": {"conditional_expression"},
                               "javascript": {"ternary_expression"},
                               "cpp": {"conditional_expression"}},
    "string_literal": {"python": {"string", "concatenated_string"},
                       "javascript": {"string", "template_string"},
                       "cpp": {"string_literal", "raw_string_literal", "char_literal",
                               "concatenated_string"}},
    "numeric_literal": {"python": {"integer", "float"}, "javascript": {"number"},
                        "cpp": {"number_literal"}},
    "boolean_literal": {l: {"true", "false"} for l in ("python", "javascript", "cpp")},
    "null_literal": {"python": {"none"}, "javascript": {"null", "undefined"},
                     "cpp": {"null"}},
    "array_literal": {"python": {"list"}, "javascript": {"array"},
                      "cpp": {"initializer_list"}},
    "object_literal": {"python": {"dictionary"}, "javascript": {"object"}},
    "annotation": {"python": {"decorator"}, "javascript": {"decorator"},
                   "cpp": {"attribute_declaration"}},
    "decorator": {"python": {"decorator"}, "javascript": {"decorator"}},
    "attribute": {"cpp": {"attribute_declaration"}},
    "access_modifier": {"cpp": {"access_specifier"}},
    "identifier": {"python": {"identifier"},
                   "javascript": {"identifier", "property_identifier",
                                  "private_property_identifier",
                                  "shorthand_property_identifier",
                                  "shorthand_property_identifier_pattern"},
                   "cpp": {"identifier", "field_identifier", "namespace_identifier"}},
    "comment": {"python": {"comment"}, "javascript": {"comment", "html_comment"},
                "cpp": {"comment"}},
    "interface_declaration": {},
}
SIMPLE["module"] = SIMPLE["program"]
SIMPLE["literal"] = {
    l: set().union(*(SIMPLE[k].get(l, set()) for k in (
        "string_literal", "numeric_literal", "boolean_literal", "null_literal",
        "array_literal", "object_literal")))
    for l in ("python", "javascript", "cpp")}
SIMPLE["literal"]["javascript"].add("regex")

_EXPR_KINDS = ("assignment_expression", "call_expression", "member_expression",
               "subscript_expression", "binary_expression", "unary_expression",
               "conditional_expression")


def _parent_type(node):
    p = node.parent
    return p.type if p is not None else None


def _in_class_body(node, lang):
    p = node.parent
    if lang == "python":
        if p is not None and p.type == "decorated_definition":
            p = p.parent
        return (p is not None and p.type == "block" and p.parent is not None
                and p.parent.type == "class_definition")
    if lang == "cpp":
        while p is not None and p.type in ("template_declaration",):
            p = p.parent
        return p is not None and p.type == "field_declaration_list"
    return False


def _has_body(node):
    return node.child_by_field_name("body") is not None


def _cpp_is_function_decl(node):
    """A cpp `declaration` whose declarator is a function declarator."""
    for d in node.children_by_field_name("declarator"):
        while d is not None and d.type in ("pointer_declarator", "reference_declarator",
                                           "attributed_declarator"):
            d = d.child_by_field_name("declarator") or (
                d.named_children[-1] if d.named_children else None)
        if d is not None and d.type == "function_declarator":
            return True
    return False


def _cpp_is_const(node):
    for c in node.children:
        if c.type == "type_qualifier" and c.text.strip() in (b"const", b"constexpr",
                                                             b"constinit", b"consteval"):
            return True
        if c.type == "storage_class_specifier" and c.text.strip() == b"constexpr":
            return True
    return False


def _py_assignment_stmt(node):
    return node.type == "assignment" and _parent_type(node) == "expression_statement"


def _py_const_assignment(node):
    if not _py_assignment_stmt(node):
        return False
    left = node.child_by_field_name("left")
    if left is None or left.type != "identifier":
        return False
    name = left.text.decode("utf-8", "replace")
    return name.upper() == name and any(ch.isalpha() for ch in name)


def _is_statement_type(t):
    return t.endswith("_statement") or t in ("for_range_loop",)


def _cpp_is_type(node):
    if node.type == "type_descriptor":
        return True
    p = node.parent
    if p is None or p.type == "type_descriptor":
        return False
    tf = p.child_by_field_name("type")
    return tf is not None and tf.start_byte == node.start_byte \
        and tf.end_byte == node.end_byte and tf.type == node.type


def match_node(sel, node, lang):
    if lang in NEW_SIMPLE:
        return match_node_new(sel, node, lang)
    t = node.type
    if sel == "operator":
        return _match_operator(node, lang)
    if not node.is_named:
        return False
    if sel == "type" and lang == "cpp":
        return _cpp_is_type(node)
    if sel in SIMPLE:
        return t in SIMPLE[sel].get(lang, ())
    if sel == "function_declaration":
        if lang == "python":
            return t == "function_definition" and not _in_class_body(node, lang)
        if lang == "javascript":
            return t in ("function_declaration", "generator_function_declaration")
        if t == "function_definition":
            return not _in_class_body(node, lang)
        return t == "declaration" and _cpp_is_function_decl(node)
    if sel == "method_declaration":
        if lang == "python":
            return t == "function_definition" and _in_class_body(node, lang)
        if lang == "javascript":
            return t == "method_definition"
        if t == "function_definition":
            return _in_class_body(node, lang)
        return t == "field_declaration" and _cpp_is_function_decl(node)
    if sel == "class_declaration":
        if lang == "python":
            return t == "class_definition"
        if lang == "javascript":
            return t in ("class_declaration", "class")
        return t == "class_specifier" and _has_body(node)
    if sel == "struct_declaration":
        return lang == "cpp" and t == "struct_specifier" and _has_body(node)
    if sel == "enum_declaration":
        return lang == "cpp" and t == "enum_specifier" and _has_body(node)
    if sel == "field_declaration":
        if lang == "python":
            return _py_assignment_stmt(node) and _in_class_body(node.parent, lang)
        if lang == "javascript":
            return t == "field_definition"
        return t == "field_declaration" and not _cpp_is_function_decl(node)
    if sel == "variable_declaration":
        if lang == "python":
            return _py_assignment_stmt(node)
        if lang == "javascript":
            return t in ("lexical_declaration", "variable_declaration")
        return t == "declaration" and not _cpp_is_function_decl(node)
    if sel == "constant_declaration":
        if lang == "python":
            return _py_const_assignment(node)
        if lang == "javascript":
            return t == "lexical_declaration" and node.children \
                and node.children[0].type == "const"
        return t == "declaration" and not _cpp_is_function_decl(node) \
            and _cpp_is_const(node)
    if sel in ("declaration", "definition"):
        if lang == "python":
            return t in ("function_definition", "class_definition")
        if lang == "javascript":
            if sel == "declaration":
                return t in ("lexical_declaration", "variable_declaration",
                             "function_declaration", "generator_function_declaration",
                             "class_declaration")
            return t in ("function_declaration", "generator_function_declaration",
                         "class_declaration", "method_definition")
        if sel == "declaration":
            return t in ("declaration", "field_declaration", "type_definition",
                         "alias_declaration")
        return t in ("function_definition", "namespace_definition") or (
            t in ("class_specifier", "struct_specifier", "enum_specifier",
                  "union_specifier") and _has_body(node))
    if sel == "parameter":
        return node.is_named and "comment" not in t and _parent_type(node) in (
            "parameters", "formal_parameters", "parameter_list", "lambda_parameters")
    if sel == "argument":
        return node.is_named and "comment" not in t and _parent_type(node) in (
            "argument_list", "arguments")
    if sel == "statement":
        return _is_statement_type(t)
    if sel == "expression":
        if any(match_node(k, node, lang) for k in _EXPR_KINDS):
            return True
        return t.endswith("_expression") and t != "parenthesized_expression"
    return False


def _match_operator(node, lang):
    if True:
        p = node.parent
        if p is None or node.is_named:
            return False
        if not any(match_node(k, p, lang) for k in (
                "binary_expression", "unary_expression", "assignment_expression")):
            return False
        op = p.child_by_field_name("operator")
        if op is not None:
            return op.start_byte == node.start_byte and op.end_byte == node.end_byte
        # e.g. python `x = 1`, `not x`, comparison operators
        return node.type not in ("(", ")", "[", "]", ",", ";", ":")
    return False


def search_selectors(text, lang, rules, make_pos, conv, data, parse_data=None):
    """rules: list of (rule_id, selector). Returns list of result dicts."""
    tree = get_parser(lang).parse(parse_data if parse_data is not None else data)
    nodes = []
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        nodes.append(n)
        stack.extend(reversed(n.children))
    results = []
    for rid, sel in rules:
        seen = set()
        for n in nodes:
            if n.is_missing or n.end_byte <= n.start_byte:
                continue
            if not match_node(sel, n, lang):
                continue
            sb, eb = n.start_byte, n.end_byte
            while eb > sb and data[eb - 1:eb] in (b"\n", b" ", b"\t", b"\r"):
                eb -= 1
            if eb <= sb or (sb, eb) in seen:
                continue
            seen.add((sb, eb))
            s, e = conv(sb), conv(eb)
            results.append({"rule_id": rid, "start": make_pos(s), "end": make_pos(e),
                            "match": text[s:e], "_s": s, "_e": e})
    return results


# ---------------------------------------------------------------------------
# Rust, Java, Go and Haskell
# ---------------------------------------------------------------------------

def _s(*names):
    return set(names)


NEW_SIMPLE = {
    "rust": {
        "program": _s("source_file"), "module": _s("source_file"),
        "namespace": _s("mod_item"),
        "import": _s("use_declaration", "extern_crate_declaration"),
        "declaration": _s("let_declaration", "const_item", "static_item", "type_item",
                          "function_item", "function_signature_item", "struct_item",
                          "enum_item", "union_item", "trait_item", "impl_item",
                          "mod_item", "field_declaration"),
        "definition": _s("function_item", "struct_item", "enum_item", "union_item",
                         "trait_item", "impl_item", "mod_item", "macro_definition"),
        "variable_declaration": _s("let_declaration", "static_item"),
        "constant_declaration": _s("const_item"),
        "type_declaration": _s("type_item"),
        "interface_declaration": _s("trait_item"),
        "struct_declaration": _s("struct_item", "union_item"),
        "enum_declaration": _s("enum_item"),
        "field_declaration": _s("field_declaration"),
        "type": _s("primitive_type", "type_identifier", "generic_type", "reference_type",
                   "pointer_type", "array_type", "tuple_type", "function_type",
                   "scoped_type_identifier", "unit_type", "dynamic_type",
                   "abstract_type", "never_type"),
        "generic_type": _s("generic_type"),
        "block": _s("block"),
        "statement": _s("expression_statement", "let_declaration", "empty_statement"),
        "return_statement": _s("return_expression"),
        "break_statement": _s("break_expression"),
        "continue_statement": _s("continue_expression"),
        "if_statement": _s("if_expression"),
        "else_clause": _s("else_clause"),
        "switch_statement": _s("match_expression"),
        "case_clause": _s("match_arm"),
        "for_statement": _s("for_expression"),
        "while_statement": _s("while_expression", "loop_expression"),
        "assignment_expression": _s("assignment_expression", "compound_assignment_expr"),
        "call_expression": _s("call_expression", "macro_invocation"),
        "member_expression": _s("field_expression"),
        "subscript_expression": _s("index_expression"),
        "binary_expression": _s("binary_expression"),
        "unary_expression": _s("unary_expression", "reference_expression"),
        "string_literal": _s("string_literal", "raw_string_literal", "char_literal"),
        "numeric_literal": _s("integer_literal", "float_literal"),
        "boolean_literal": _s("boolean_literal"),
        "array_literal": _s("array_expression"),
        "object_literal": _s("struct_expression"),
        "annotation": _s("attribute_item", "inner_attribute_item"),
        "attribute": _s("attribute_item", "inner_attribute_item"),
        "access_modifier": _s("visibility_modifier"),
        "identifier": _s("identifier", "field_identifier", "shorthand_field_identifier"),
        "comment": _s("line_comment", "block_comment"),
    },
    "java": {
        "program": _s("program"), "module": _s("program"),
        "namespace": _s("package_declaration"),
        "import": _s("import_declaration"),
        "declaration": _s("local_variable_declaration", "field_declaration",
                          "constant_declaration", "method_declaration",
                          "constructor_declaration", "class_declaration",
                          "interface_declaration", "enum_declaration",
                          "record_declaration", "annotation_type_declaration"),
        "definition": _s("method_declaration", "constructor_declaration",
                         "class_declaration", "interface_declaration",
                         "enum_declaration", "record_declaration",
                         "annotation_type_declaration"),
        "variable_declaration": _s("local_variable_declaration"),
        "method_declaration": _s("method_declaration", "constructor_declaration"),
        "class_declaration": _s("class_declaration", "record_declaration"),
        "interface_declaration": _s("interface_declaration",
                                    "annotation_type_declaration"),
        "enum_declaration": _s("enum_declaration"),
        "field_declaration": _s("field_declaration", "constant_declaration"),
        "type": _s("integral_type", "floating_point_type", "boolean_type", "void_type",
                   "type_identifier", "generic_type", "array_type",
                   "scoped_type_identifier"),
        "generic_type": _s("generic_type"),
        "block": _s("block", "constructor_body"),
        "return_statement": _s("return_statement"),
        "throw_statement": _s("throw_statement"),
        "break_statement": _s("break_statement"),
        "continue_statement": _s("continue_statement"),
        "if_statement": _s("if_statement"),
        "switch_statement": _s("switch_expression"),
        "case_clause": _s("switch_block_statement_group", "switch_rule"),
        "for_statement": _s("for_statement", "enhanced_for_statement"),
        "while_statement": _s("while_statement"),
        "do_while_statement": _s("do_statement"),
        "try_statement": _s("try_statement", "try_with_resources_statement"),
        "catch_clause": _s("catch_clause"),
        "finally_clause": _s("finally_clause"),
        "assignment_expression": _s("assignment_expression"),
        "call_expression": _s("method_invocation", "object_creation_expression"),
        "member_expression": _s("field_access"),
        "subscript_expression": _s("array_access"),
        "binary_expression": _s("binary_expression"),
        "unary_expression": _s("unary_expression", "update_expression"),
        "conditional_expression": _s("ternary_expression"),
        "string_literal": _s("string_literal", "character_literal"),
        "numeric_literal": _s("decimal_integer_literal", "hex_integer_literal",
                              "octal_integer_literal", "binary_integer_literal",
                              "decimal_floating_point_literal",
                              "hex_floating_point_literal"),
        "boolean_literal": _s("true", "false"),
        "null_literal": _s("null_literal"),
        "array_literal": _s("array_initializer"),
        "annotation": _s("annotation", "marker_annotation"),
        "identifier": _s("identifier"),
        "comment": _s("line_comment", "block_comment"),
    },
    "go": {
        "program": _s("source_file"), "module": _s("source_file"),
        "namespace": _s("package_clause"),
        "import": _s("import_declaration"),
        "declaration": _s("var_declaration", "short_var_declaration",
                          "const_declaration", "type_declaration",
                          "function_declaration", "method_declaration"),
        "definition": _s("function_declaration", "method_declaration",
                         "type_declaration"),
        "variable_declaration": _s("var_declaration", "short_var_declaration"),
        "constant_declaration": _s("const_declaration"),
        "type_declaration": _s("type_declaration"),
        "function_declaration": _s("function_declaration"),
        "method_declaration": _s("method_declaration", "method_elem"),
        "field_declaration": _s("field_declaration"),
        "generic_type": _s("generic_type"),
        "block": _s("block"),
        "return_statement": _s("return_statement"),
        "break_statement": _s("break_statement"),
        "continue_statement": _s("continue_statement"),
        "if_statement": _s("if_statement"),
        "switch_statement": _s("expression_switch_statement", "type_switch_statement",
                               "select_statement"),
        "case_clause": _s("expression_case", "default_case", "type_case",
                          "communication_case"),
        "for_statement": _s("for_statement"),
        "assignment_expression": _s("assignment_statement"),
        "call_expression": _s("call_expression"),
        "member_expression": _s("selector_expression"),
        "subscript_expression": _s("index_expression"),
        "binary_expression": _s("binary_expression"),
        "unary_expression": _s("unary_expression"),
        "string_literal": _s("interpreted_string_literal", "raw_string_literal",
                             "rune_literal"),
        "numeric_literal": _s("int_literal", "float_literal", "imaginary_literal"),
        "boolean_literal": _s("true", "false"),
        "null_literal": _s("nil"),
        "identifier": _s("identifier", "field_identifier", "package_identifier"),
        "comment": _s("comment"),
    },
    "haskell": {
        "program": _s("haskell"), "module": _s("haskell"),
        "import": _s("import"),
        "export": _s("exports"),
        "declaration": _s("bind", "function", "signature", "data_type", "newtype",
                          "type_synomym", "type_family", "data_family", "class",
                          "instance", "foreign_import", "pattern_synonym"),
        "definition": _s("bind", "function", "data_type", "newtype", "class",
                         "instance"),
        "variable_declaration": _s("bind"),
        "type_declaration": _s("type_synomym", "data_type", "newtype", "type_family",
                               "data_family"),
        "class_declaration": _s("class"),
        "interface_declaration": _s("class"),
        "field_declaration": _s("field"),
        "block": _s("do"),
        "if_statement": _s("conditional"),
        "conditional_expression": _s("conditional"),
        "switch_statement": _s("case"),
        "case_clause": _s("alternative"),
        "call_expression": _s("apply"),
        "member_expression": _s("projection"),
        "binary_expression": _s("infix"),
        "unary_expression": _s("negation"),
        "string_literal": _s("string", "char"),
        "numeric_literal": _s("integer", "float"),
        "array_literal": _s("list"),
        "object_literal": _s("record"),
        "annotation": _s("pragma"),
        "identifier": _s("variable"),
        "comment": _s("comment", "haddock"),
    },
}
for _l, _m in NEW_SIMPLE.items():
    _m["literal"] = set().union(*(_m.get(k, set()) for k in (
        "string_literal", "numeric_literal", "boolean_literal", "null_literal",
        "array_literal", "object_literal")))
NEW_SIMPLE["haskell"]["literal"].add("literal")
NEW_SIMPLE["go"]["literal"].add("composite_literal")

_PARAM_PARENTS = {
    "rust": ("parameters", "closure_parameters"),
    "java": ("formal_parameters", "inferred_parameters"),
    "go": ("parameter_list",),
    "haskell": ("patterns",),
}
_ARG_PARENTS = {"rust": ("arguments",), "java": ("argument_list",),
                "go": ("argument_list",)}
_GO_TYPES = _s("type_identifier", "qualified_type", "pointer_type", "slice_type",
               "array_type", "implicit_length_array_type", "map_type", "channel_type",
               "function_type", "struct_type", "interface_type", "generic_type",
               "negated_type")
_EXPR_EXTRA = {
    "rust": _s("closure_expression", "try_expression", "type_cast_expression",
               "if_expression", "match_expression", "macro_invocation"),
    "java": _s("lambda_expression", "instanceof_expression", "cast_expression",
               "method_reference"),
    "go": _s("func_literal", "slice_expression", "type_assertion_expression",
             "type_conversion_expression"),
    "haskell": _s("apply", "infix", "negation", "conditional", "case", "lambda",
                  "let_in", "do", "projection", "left_section", "right_section"),
}
_JAVA_ACCESS = (b"public", b"private", b"protected")


def _go_type_spec_kind(node):
    """For a Go type_spec/type_declaration return its type node type."""
    if node.type == "type_declaration":
        specs = [c for c in node.named_children if c.type == "type_spec"]
        if len(specs) != 1:
            return None
        node = specs[0]
    if node.type != "type_spec":
        return None
    t = node.child_by_field_name("type")
    return t.type if t is not None else None


def _go_decl_of_kind(node, kind):
    if node.type == "type_declaration":
        return _go_type_spec_kind(node) == kind
    if node.type == "type_spec":
        p = node.parent
        return _go_type_spec_kind(node) == kind and not (
            p is not None and _go_type_spec_kind(p) == kind)
    return False


def _rust_in_impl(node):
    p = node.parent
    return (p is not None and p.type == "declaration_list" and p.parent is not None
            and p.parent.type in ("impl_item", "trait_item"))


def _hs_toplevel_or_local(node):
    p = node.parent
    return p is not None and p.type in ("declarations", "local_binds")


def _hs_in_class(node):
    p = node.parent
    return p is not None and p.type in ("class_declarations", "instance_declarations")


def match_node_new(sel, node, lang):
    t = node.type
    if sel == "operator":
        if lang == "haskell":
            return t == "operator" and _parent_type(node) in ("infix", "left_section",
                                                               "right_section")
        return _match_operator(node, lang)
    if sel == "access_modifier" and lang == "java":
        return (not node.is_named and _parent_type(node) == "modifiers"
                and node.text in _JAVA_ACCESS)
    if not node.is_named:
        return False
    table = NEW_SIMPLE[lang]
    if sel == "parameter":
        return "comment" not in t and _parent_type(node) in _PARAM_PARENTS.get(lang, ())
    if sel == "argument":
        if lang == "haskell":
            p = node.parent
            if p is None or p.type != "apply":
                return False
            a = p.child_by_field_name("argument")
            return a is not None and a.start_byte == node.start_byte \
                and a.end_byte == node.end_byte
        return "comment" not in t and _parent_type(node) in _ARG_PARENTS.get(lang, ())
    if sel == "statement":
        if lang == "rust":
            return t in table["statement"]
        if lang == "haskell":
            return _parent_type(node) == "do" and "comment" not in t
        return t.endswith("_statement")
    if sel == "expression":
        if any(match_node_new(k, node, lang) for k in _EXPR_KINDS):
            return True
        if t in _EXPR_EXTRA.get(lang, ()):
            return True
        return t.endswith("_expression") and t != "parenthesized_expression"
    if lang == "rust" and sel in ("function_declaration", "method_declaration"):
        if t not in ("function_item", "function_signature_item"):
            return False
        return _rust_in_impl(node) == (sel == "method_declaration")
    if lang == "go":
        if sel == "struct_declaration":
            return _go_decl_of_kind(node, "struct_type")
        if sel == "interface_declaration":
            return _go_decl_of_kind(node, "interface_type")
        if sel == "type":
            if t not in _GO_TYPES:
                return False
            p = node.parent
            if p is not None:
                nm = p.child_by_field_name("name")
                if nm is not None and nm.start_byte == node.start_byte \
                        and nm.end_byte == node.end_byte:
                    return False
            return True
        if sel == "array_literal" or sel == "object_literal":
            if t != "composite_literal":
                return False
            ty = node.child_by_field_name("type")
            is_arr = ty is not None and ty.type in (
                "slice_type", "array_type", "implicit_length_array_type")
            return is_arr == (sel == "array_literal")
    if lang == "java":
        if sel == "constant_declaration":
            if t == "constant_declaration":
                return True
            if t not in ("local_variable_declaration", "field_declaration"):
                return False
            for c in node.children:
                if c.type == "modifiers":
                    return any(m.type == "final" for m in c.children)
            return False
        if sel == "type":
            if t not in table["type"]:
                return False
            p = node.parent
            if p is not None:
                nm = p.child_by_field_name("name")
                if nm is not None and nm.start_byte == node.start_byte \
                        and nm.end_byte == node.end_byte:
                    return False
            return True
    if lang == "haskell":
        if sel == "function_declaration":
            return t == "function" and _hs_toplevel_or_local(node)
        if sel == "method_declaration":
            return t in ("function", "signature", "bind") and _hs_in_class(node)
        if sel == "boolean_literal":
            return t == "constructor" and node.text in (b"True", b"False")
        if sel in ("declaration", "definition", "variable_declaration"):
            if t in ("function", "bind") and not (
                    _hs_toplevel_or_local(node) or _hs_in_class(node)):
                return False
    return t in table.get(sel, ())
