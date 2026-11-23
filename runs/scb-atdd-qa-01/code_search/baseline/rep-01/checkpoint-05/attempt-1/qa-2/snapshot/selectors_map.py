"""Mapping of generic selector node types onto tree-sitter node types."""

SELECTOR_TYPES = [
    "program", "module", "namespace", "import", "export", "declaration",
    "definition", "variable_declaration", "constant_declaration",
    "type_declaration", "function_declaration", "method_declaration",
    "class_declaration", "interface_declaration", "struct_declaration",
    "enum_declaration", "field_declaration", "type", "generic_type",
    "parameter", "argument", "block", "statement", "return_statement",
    "throw_statement", "break_statement", "continue_statement", "if_statement",
    "else_clause", "switch_statement", "case_clause", "for_statement",
    "while_statement", "do_while_statement", "try_statement", "catch_clause",
    "finally_clause", "expression", "assignment_expression", "call_expression",
    "member_expression", "subscript_expression", "binary_expression",
    "unary_expression", "conditional_expression", "literal", "string_literal",
    "numeric_literal", "boolean_literal", "null_literal", "array_literal",
    "object_literal", "annotation", "decorator", "attribute",
    "access_modifier", "operator", "identifier", "comment",
]
SELECTOR_SET = set(SELECTOR_TYPES)


def _types(*names):
    s = set(names)
    return lambda n: n.is_named and n.type in s


def _never(n):
    return False


def _any(*preds):
    return lambda n: any(p(n) for p in preds)


def _parent_is(node, *types):
    p = node.parent
    return p is not None and p.type in types


def _named_child_of(*parent_types):
    def pred(n):
        return (n.is_named and n.type != "comment" and not n.is_extra
                and _parent_is(n, *parent_types))
    return pred


def _operator(n):
    if n.is_named or n.parent is None:
        return False
    p = n.parent
    for i, c in enumerate(p.children):
        if c.id == n.id:
            f = p.field_name_for_child(i)
            return f in ("operator", "operators")
    return False


# ---------------------------------------------------------------- python
def _py_in_class(n):
    p = n.parent
    if p is not None and p.type == "decorated_definition":
        p = p.parent
    return p is not None and p.type == "block" and p.parent is not None \
        and p.parent.type == "class_definition"


def _py_method(n):
    return n.type == "function_definition" and _py_in_class(n)


def _py_function(n):
    return n.type == "function_definition" and not _py_in_class(n)


def _py_assignment_stmt(n):
    # `x = 1` / `x: int = 1` at statement level
    return n.type == "assignment" and _parent_is(n, "expression_statement")


def _py_field(n):
    if not _py_assignment_stmt(n):
        return False
    stmt = n.parent
    return _py_in_class(stmt)


def _py_constant(n):
    if not _py_assignment_stmt(n):
        return False
    left = n.child_by_field_name("left")
    if left is None or left.type != "identifier":
        return False
    name = left.text.decode("utf-8", "replace")
    return name.upper() == name and any(ch.isalpha() for ch in name)


_PY_STATEMENTS = {
    "expression_statement", "return_statement", "pass_statement",
    "break_statement", "continue_statement", "if_statement", "for_statement",
    "while_statement", "try_statement", "with_statement", "raise_statement",
    "import_statement", "import_from_statement", "future_import_statement",
    "assert_statement", "delete_statement", "global_statement",
    "nonlocal_statement", "exec_statement", "print_statement",
    "match_statement", "type_alias_statement", "function_definition",
    "class_definition", "decorated_definition",
}

_PY_STRING = _any(
    lambda n: n.type == "string" and not _parent_is(n, "concatenated_string"),
    _types("concatenated_string"),
)

PYTHON = {
    "program": _types("module"),
    "module": _types("module"),
    "namespace": _never,
    "import": _types("import_statement", "import_from_statement",
                     "future_import_statement"),
    "export": _never,
    "declaration": _any(_types("function_definition", "class_definition",
                               "type_alias_statement"), _py_assignment_stmt),
    "definition": _types("function_definition", "class_definition"),
    "variable_declaration": _py_assignment_stmt,
    "constant_declaration": _py_constant,
    "type_declaration": _types("type_alias_statement"),
    "function_declaration": _py_function,
    "method_declaration": _py_method,
    "class_declaration": _types("class_definition"),
    "interface_declaration": _never,
    "struct_declaration": _never,
    "enum_declaration": _never,
    "field_declaration": _py_field,
    "type": _types("type"),
    "generic_type": _types("generic_type"),
    "parameter": _named_child_of("parameters", "lambda_parameters"),
    "argument": lambda n: _named_child_of("argument_list")(n),
    "block": _types("block"),
    "statement": lambda n: n.is_named and n.type in _PY_STATEMENTS,
    "return_statement": _types("return_statement"),
    "throw_statement": _types("raise_statement"),
    "break_statement": _types("break_statement"),
    "continue_statement": _types("continue_statement"),
    "if_statement": _types("if_statement"),
    "else_clause": _types("else_clause", "elif_clause"),
    "switch_statement": _types("match_statement"),
    "case_clause": _types("case_clause"),
    "for_statement": _types("for_statement"),
    "while_statement": _types("while_statement"),
    "do_while_statement": _never,
    "try_statement": _types("try_statement"),
    "catch_clause": _types("except_clause", "except_group_clause"),
    "finally_clause": _types("finally_clause"),
    "expression": _types("expression_statement"),
    "assignment_expression": _types("assignment", "augmented_assignment",
                                    "named_expression"),
    "call_expression": _types("call"),
    "member_expression": _types("attribute"),
    "subscript_expression": _types("subscript"),
    "binary_expression": _types("binary_operator", "boolean_operator",
                                "comparison_operator"),
    "unary_expression": _types("unary_operator", "not_operator"),
    "conditional_expression": _types("conditional_expression"),
    "string_literal": _PY_STRING,
    "numeric_literal": _types("integer", "float"),
    "boolean_literal": _types("true", "false"),
    "null_literal": _types("none"),
    "array_literal": _types("list", "tuple"),
    "object_literal": _types("dictionary"),
    "annotation": _types("decorator"),
    "decorator": _types("decorator"),
    "attribute": _never,
    "access_modifier": _never,
    "operator": _operator,
    "identifier": _types("identifier"),
    "comment": _types("comment"),
}
PYTHON["literal"] = _any(PYTHON["string_literal"], PYTHON["numeric_literal"],
                         PYTHON["boolean_literal"], PYTHON["null_literal"])


# ------------------------------------------------------------ javascript
def _js_const(n):
    return n.type == "lexical_declaration" and n.child_count > 0 \
        and n.children[0].type == "const"


_JS_DECL = ("lexical_declaration", "variable_declaration",
            "function_declaration", "generator_function_declaration",
            "class_declaration")

JAVASCRIPT = {
    "program": _types("program"),
    "module": _types("program"),
    "namespace": _never,
    "import": _types("import_statement"),
    "export": _types("export_statement"),
    "declaration": _types(*_JS_DECL),
    "definition": _types("function_declaration",
                         "generator_function_declaration",
                         "class_declaration", "method_definition"),
    "variable_declaration": _types("lexical_declaration",
                                   "variable_declaration"),
    "constant_declaration": _js_const,
    "type_declaration": _never,
    "function_declaration": _types("function_declaration",
                                   "generator_function_declaration"),
    "method_declaration": _types("method_definition"),
    "class_declaration": _types("class_declaration"),
    "interface_declaration": _never,
    "struct_declaration": _never,
    "enum_declaration": _never,
    "field_declaration": _types("field_definition"),
    "type": _never,
    "generic_type": _never,
    "parameter": _named_child_of("formal_parameters"),
    "argument": _named_child_of("arguments"),
    "block": _types("statement_block"),
    "statement": lambda n: n.is_named and (
        n.type.endswith("_statement") or n.type in _JS_DECL),
    "return_statement": _types("return_statement"),
    "throw_statement": _types("throw_statement"),
    "break_statement": _types("break_statement"),
    "continue_statement": _types("continue_statement"),
    "if_statement": _types("if_statement"),
    "else_clause": _types("else_clause"),
    "switch_statement": _types("switch_statement"),
    "case_clause": _types("switch_case", "switch_default"),
    "for_statement": _types("for_statement", "for_in_statement"),
    "while_statement": _types("while_statement"),
    "do_while_statement": _types("do_statement"),
    "try_statement": _types("try_statement"),
    "catch_clause": _types("catch_clause"),
    "finally_clause": _types("finally_clause"),
    "expression": _types("expression_statement"),
    "assignment_expression": _types("assignment_expression",
                                    "augmented_assignment_expression"),
    "call_expression": _types("call_expression", "new_expression"),
    "member_expression": _types("member_expression"),
    "subscript_expression": _types("subscript_expression"),
    "binary_expression": _types("binary_expression"),
    "unary_expression": _types("unary_expression", "update_expression"),
    "conditional_expression": _types("ternary_expression"),
    "string_literal": _types("string", "template_string"),
    "numeric_literal": _types("number"),
    "boolean_literal": _types("true", "false"),
    "null_literal": _types("null", "undefined"),
    "array_literal": _types("array"),
    "object_literal": _types("object"),
    "annotation": _types("decorator"),
    "decorator": _types("decorator"),
    "attribute": _never,
    "access_modifier": _never,
    "operator": _operator,
    "identifier": _types("identifier", "property_identifier",
                         "shorthand_property_identifier",
                         "private_property_identifier"),
    "comment": _types("comment"),
}
JAVASCRIPT["literal"] = _any(
    JAVASCRIPT["string_literal"], JAVASCRIPT["numeric_literal"],
    JAVASCRIPT["boolean_literal"], _types("null", "undefined"),
    _types("regex"))


# -------------------------------------------------------------------- cpp
def _has_body(n):
    return n.child_by_field_name("body") is not None


def _cpp_spec(*types):
    return lambda n: n.type in types and _has_body(n)


def _declarator_chain(n):
    d = n.child_by_field_name("declarator")
    while d is not None:
        yield d
        d = d.child_by_field_name("declarator")


def _cpp_is_function_decl(n):
    for d in n.children_by_field_name("declarator"):
        cur = d
        while cur is not None:
            if cur.type == "function_declarator":
                return True
            if cur.type in ("init_declarator",):
                break
            cur = cur.child_by_field_name("declarator")
    return False


def _cpp_in_class(n):
    p = n.parent
    if p is not None and p.type == "template_declaration":
        p = p.parent
    return p is not None and p.type == "field_declaration_list"


def _cpp_qualified_method(n):
    for d in _declarator_chain(n):
        if d.type == "function_declarator":
            inner = d.child_by_field_name("declarator")
            return inner is not None and inner.type == "qualified_identifier"
    return False


def _cpp_method(n):
    if n.type == "function_definition":
        return _cpp_in_class(n) or _cpp_qualified_method(n)
    if n.type in ("field_declaration", "declaration"):
        return _cpp_in_class(n) and _cpp_is_function_decl(n)
    return False


def _cpp_function(n):
    if n.type == "function_definition":
        return not _cpp_method(n)
    if n.type == "declaration":
        return _cpp_is_function_decl(n) and not _cpp_in_class(n)
    return False


def _cpp_variable(n):
    return n.type == "declaration" and not _cpp_is_function_decl(n)


def _cpp_constant(n):
    if not _cpp_variable(n):
        return False
    for c in n.children:
        if c.type == "type_qualifier" and c.text in (b"const", b"constexpr",
                                                      b"constinit"):
            return True
    return False


def _cpp_field(n):
    return n.type == "field_declaration" and not _cpp_is_function_decl(n)


_CPP_STATEMENTS = {
    "expression_statement", "compound_statement", "return_statement",
    "break_statement", "continue_statement", "if_statement", "for_statement",
    "for_range_loop", "while_statement", "do_statement", "switch_statement",
    "case_statement", "try_statement", "throw_statement", "goto_statement",
    "labeled_statement", "co_return_statement", "co_yield_statement",
    "declaration",
}

_CPP_TYPE_DECL = _any(
    _types("type_definition", "alias_declaration"),
    _cpp_spec("class_specifier", "struct_specifier", "enum_specifier",
              "union_specifier"))

CPP = {
    "program": _types("translation_unit"),
    "module": _types("translation_unit"),
    "namespace": _types("namespace_definition"),
    "import": _types("preproc_include"),
    "export": _never,
    "declaration": _any(_types("declaration", "function_definition",
                               "namespace_definition", "template_declaration"),
                        _CPP_TYPE_DECL),
    "definition": _any(_types("function_definition", "namespace_definition"),
                       _cpp_spec("class_specifier", "struct_specifier",
                                 "enum_specifier", "union_specifier")),
    "variable_declaration": _cpp_variable,
    "constant_declaration": _cpp_constant,
    "type_declaration": _CPP_TYPE_DECL,
    "function_declaration": _cpp_function,
    "method_declaration": _cpp_method,
    "class_declaration": _cpp_spec("class_specifier"),
    "interface_declaration": _never,
    "struct_declaration": _cpp_spec("struct_specifier"),
    "enum_declaration": _cpp_spec("enum_specifier"),
    "field_declaration": _cpp_field,
    "type": _types("primitive_type", "type_identifier",
                   "sized_type_specifier", "template_type"),
    "generic_type": _types("template_type"),
    "parameter": _types("parameter_declaration",
                        "optional_parameter_declaration",
                        "variadic_parameter_declaration"),
    "argument": _named_child_of("argument_list"),
    "block": _types("compound_statement"),
    "statement": lambda n: n.is_named and n.type in _CPP_STATEMENTS and not (
        n.type == "compound_statement"
        and _parent_is(n, "function_definition", "lambda_expression")),
    "return_statement": _types("return_statement"),
    "throw_statement": _types("throw_statement"),
    "break_statement": _types("break_statement"),
    "continue_statement": _types("continue_statement"),
    "if_statement": _types("if_statement"),
    "else_clause": _types("else_clause"),
    "switch_statement": _types("switch_statement"),
    "case_clause": _types("case_statement"),
    "for_statement": _types("for_statement", "for_range_loop"),
    "while_statement": _types("while_statement"),
    "do_while_statement": _types("do_statement"),
    "try_statement": _types("try_statement"),
    "catch_clause": _types("catch_clause"),
    "finally_clause": _never,
    "expression": _types("expression_statement"),
    "assignment_expression": _types("assignment_expression"),
    "call_expression": _types("call_expression"),
    "member_expression": _types("field_expression"),
    "subscript_expression": _types("subscript_expression"),
    "binary_expression": _types("binary_expression"),
    "unary_expression": _types("unary_expression", "update_expression",
                               "pointer_expression"),
    "conditional_expression": _types("conditional_expression"),
    "string_literal": lambda n: n.is_named and (
        n.type == "concatenated_string"
        or (n.type in ("string_literal", "raw_string_literal")
            and not _parent_is(n, "concatenated_string"))),
    "numeric_literal": _types("number_literal"),
    "boolean_literal": _types("true", "false"),
    "null_literal": _types("null"),
    "array_literal": _types("initializer_list"),
    "object_literal": _never,
    "annotation": _types("attribute_declaration"),
    "decorator": _never,
    "attribute": _types("attribute_declaration"),
    "access_modifier": _types("access_specifier"),
    "operator": _operator,
    "identifier": _types("identifier", "field_identifier",
                         "namespace_identifier", "type_identifier"),
    "comment": _types("comment"),
}
CPP["literal"] = _any(CPP["string_literal"], CPP["numeric_literal"],
                      CPP["boolean_literal"], CPP["null_literal"],
                      _types("char_literal"))

TABLES = {"python": PYTHON, "javascript": JAVASCRIPT, "cpp": CPP}


def find_selector_nodes(selector, lang, tree):
    """Yield nodes matching the generic selector in document pre-order."""
    pred = TABLES[lang][selector]
    if pred is _never:
        return
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        if pred(n):
            yield n
        stack.extend(reversed(n.children))


# ------------------------------------------------------------- helpers
def _field_child_of(parent_types, field):
    """Node stored in `field` of a parent whose type is in parent_types."""
    def pred(n):
        p = n.parent
        if p is None or p.type not in parent_types or not n.is_named:
            return False
        for i, c in enumerate(p.children):
            if c.id == n.id:
                return p.field_name_for_child(i) == field
        return False
    return pred


def _tokens_in(parent_types, *tokens):
    s = set(tokens)
    return lambda n: (not n.is_named) and n.type in s \
        and _parent_is(n, *parent_types)


# ---------------------------------------------------------------- rust
def _rs_in_impl(n):
    p = n.parent
    return p is not None and p.type == "declaration_list" and \
        p.parent is not None and p.parent.type in ("impl_item", "trait_item")


_RS_DECL = (
    "function_item", "function_signature_item", "struct_item", "enum_item",
    "union_item", "trait_item", "impl_item", "type_item", "const_item",
    "static_item", "let_declaration", "mod_item", "macro_definition",
    "associated_type",
)
_RS_STATEMENTS = set(_RS_DECL) | {
    "expression_statement", "use_declaration", "extern_crate_declaration",
    "empty_statement",
}
_RS_TYPES = ("primitive_type", "type_identifier", "generic_type",
             "scoped_type_identifier", "reference_type", "pointer_type",
             "array_type", "tuple_type", "function_type", "unit_type",
             "dynamic_type", "abstract_type", "never_type")
_RS_COMMENT = _types("line_comment", "block_comment")

RUST = {
    "program": _types("source_file"),
    "module": _any(_types("source_file"),
                   lambda n: n.type == "mod_item" and _has_body(n)),
    "namespace": _types("mod_item"),
    "import": _types("use_declaration", "extern_crate_declaration"),
    "export": _never,
    "declaration": _types(*_RS_DECL),
    "definition": lambda n: n.type in ("function_item", "struct_item",
                                       "enum_item", "union_item",
                                       "trait_item", "impl_item", "mod_item",
                                       "macro_definition"),
    "variable_declaration": _types("let_declaration", "static_item"),
    "constant_declaration": _types("const_item"),
    "type_declaration": _types("type_item", "struct_item", "enum_item",
                               "union_item", "trait_item", "associated_type"),
    "function_declaration": lambda n: n.type in (
        "function_item", "function_signature_item") and not _rs_in_impl(n),
    "method_declaration": lambda n: n.type in (
        "function_item", "function_signature_item") and _rs_in_impl(n),
    "class_declaration": _never,
    "interface_declaration": _types("trait_item"),
    "struct_declaration": _types("struct_item", "union_item"),
    "enum_declaration": _types("enum_item"),
    "field_declaration": _types("field_declaration"),
    "type": _types(*_RS_TYPES),
    "generic_type": _types("generic_type"),
    "parameter": _types("parameter", "self_parameter", "variadic_parameter"),
    "argument": _named_child_of("arguments"),
    "block": _types("block"),
    "statement": lambda n: n.is_named and n.type in _RS_STATEMENTS,
    "return_statement": _types("return_expression"),
    "throw_statement": _never,
    "break_statement": _types("break_expression"),
    "continue_statement": _types("continue_expression"),
    "if_statement": _types("if_expression"),
    "else_clause": _types("else_clause"),
    "switch_statement": _types("match_expression"),
    "case_clause": _types("match_arm"),
    "for_statement": _types("for_expression"),
    "while_statement": _types("while_expression", "loop_expression"),
    "do_while_statement": _never,
    "try_statement": _never,
    "catch_clause": _never,
    "finally_clause": _never,
    "expression": _types("expression_statement"),
    "assignment_expression": _types("assignment_expression",
                                    "compound_assignment_expr"),
    "call_expression": _types("call_expression", "macro_invocation"),
    "member_expression": _types("field_expression"),
    "subscript_expression": _types("index_expression"),
    "binary_expression": _types("binary_expression"),
    "unary_expression": _types("unary_expression", "reference_expression"),
    "conditional_expression": _never,
    "string_literal": _types("string_literal", "raw_string_literal"),
    "numeric_literal": _types("integer_literal", "float_literal"),
    "boolean_literal": _types("boolean_literal"),
    "null_literal": _never,
    "array_literal": _types("array_expression"),
    "object_literal": _types("struct_expression"),
    "annotation": _types("attribute_item", "inner_attribute_item"),
    "decorator": _never,
    "attribute": _types("attribute_item", "inner_attribute_item"),
    "access_modifier": _types("visibility_modifier"),
    "operator": _operator,
    "identifier": _types("identifier", "field_identifier", "type_identifier",
                         "shorthand_field_identifier"),
    "comment": _RS_COMMENT,
}
RUST["literal"] = _any(RUST["string_literal"], RUST["numeric_literal"],
                       RUST["boolean_literal"], _types("char_literal"))


# ---------------------------------------------------------------- java
_JAVA_TYPE_DECL = ("class_declaration", "interface_declaration",
                   "enum_declaration", "record_declaration",
                   "annotation_type_declaration")
_JAVA_STATEMENTS = {
    "expression_statement", "local_variable_declaration", "block",
    "return_statement", "throw_statement", "break_statement",
    "continue_statement", "if_statement", "for_statement",
    "enhanced_for_statement", "while_statement", "do_statement",
    "try_statement", "try_with_resources_statement", "switch_expression",
    "synchronized_statement", "labeled_statement", "assert_statement",
    "yield_statement", "empty_statement", "local_class_declaration",
}


def _java_const(n):
    if n.type not in ("field_declaration", "local_variable_declaration",
                      "constant_declaration"):
        return False
    if n.type == "constant_declaration":
        return True
    for c in n.children:
        if c.type == "modifiers":
            return any(m.type == "final" for m in c.children)
    return False


def _java_stmt(n):
    if not n.is_named or n.type not in _JAVA_STATEMENTS:
        return False
    if n.type == "block" and _parent_is(n, "method_declaration",
                                        "constructor_declaration",
                                        "lambda_expression",
                                        "static_initializer"):
        return False
    if n.type == "switch_expression":
        return _parent_is(n, "block", "switch_block_statement_group",
                          "program", "labeled_statement")
    return True


JAVA = {
    "program": _types("program"),
    "module": _types("program"),
    "namespace": _types("package_declaration"),
    "import": _types("import_declaration"),
    "export": _never,
    "declaration": _types("local_variable_declaration", "field_declaration",
                          "constant_declaration", "method_declaration",
                          "constructor_declaration", *_JAVA_TYPE_DECL),
    "definition": _types("method_declaration", "constructor_declaration",
                         *_JAVA_TYPE_DECL),
    "variable_declaration": _types("local_variable_declaration",
                                   "field_declaration"),
    "constant_declaration": _java_const,
    "type_declaration": _types(*_JAVA_TYPE_DECL),
    "function_declaration": _never,
    "method_declaration": _types("method_declaration",
                                 "constructor_declaration"),
    "class_declaration": _types("class_declaration", "record_declaration"),
    "interface_declaration": _types("interface_declaration",
                                    "annotation_type_declaration"),
    "struct_declaration": _never,
    "enum_declaration": _types("enum_declaration"),
    "field_declaration": _types("field_declaration", "constant_declaration"),
    "type": _types("integral_type", "floating_point_type", "boolean_type",
                   "void_type", "type_identifier", "generic_type",
                   "array_type", "scoped_type_identifier"),
    "generic_type": _types("generic_type"),
    "parameter": _types("formal_parameter", "spread_parameter",
                        "receiver_parameter"),
    "argument": _named_child_of("argument_list"),
    "block": _types("block"),
    "statement": _java_stmt,
    "return_statement": _types("return_statement"),
    "throw_statement": _types("throw_statement"),
    "break_statement": _types("break_statement"),
    "continue_statement": _types("continue_statement"),
    "if_statement": _types("if_statement"),
    "else_clause": _field_child_of(("if_statement",), "alternative"),
    "switch_statement": _types("switch_expression"),
    "case_clause": _types("switch_block_statement_group", "switch_rule"),
    "for_statement": _types("for_statement", "enhanced_for_statement"),
    "while_statement": _types("while_statement"),
    "do_while_statement": _types("do_statement"),
    "try_statement": _types("try_statement", "try_with_resources_statement"),
    "catch_clause": _types("catch_clause"),
    "finally_clause": _types("finally_clause"),
    "expression": _types("expression_statement"),
    "assignment_expression": _types("assignment_expression"),
    "call_expression": _types("method_invocation",
                              "object_creation_expression"),
    "member_expression": _types("field_access"),
    "subscript_expression": _types("array_access"),
    "binary_expression": _types("binary_expression"),
    "unary_expression": _types("unary_expression", "update_expression"),
    "conditional_expression": _types("ternary_expression"),
    "string_literal": _types("string_literal", "text_block"),
    "numeric_literal": _types("decimal_integer_literal",
                              "hex_integer_literal", "octal_integer_literal",
                              "binary_integer_literal",
                              "decimal_floating_point_literal",
                              "hex_floating_point_literal"),
    "boolean_literal": _types("true", "false"),
    "null_literal": _types("null_literal"),
    "array_literal": _types("array_initializer"),
    "object_literal": _never,
    "annotation": _types("annotation", "marker_annotation"),
    "decorator": _never,
    "attribute": _never,
    "access_modifier": _tokens_in(("modifiers",), "public", "private",
                                  "protected"),
    "operator": _operator,
    "identifier": _types("identifier", "type_identifier"),
    "comment": _types("line_comment", "block_comment"),
}
JAVA["literal"] = _any(JAVA["string_literal"], JAVA["numeric_literal"],
                       JAVA["boolean_literal"], JAVA["null_literal"],
                       _types("character_literal"))


# ------------------------------------------------------------------ go
def _go_type_spec_of(kind):
    """A `type X struct{...}` declaration (whole declaration when it holds a
    single spec; the individual spec inside a grouped `type ( ... )`)."""
    def is_spec(n):
        if n.type != "type_spec":
            return False
        t = n.child_by_field_name("type")
        return t is not None and t.type == kind

    def pred(n):
        if n.type == "type_declaration":
            specs = [c for c in n.children if c.is_named and not c.is_extra
                     and c.type != "comment"]
            grouped = any(not c.is_named and c.type == "(" for c in n.children)
            return not grouped and len(specs) == 1 and is_spec(specs[0])
        if is_spec(n):
            p = n.parent
            return p is None or any(not c.is_named and c.type == "("
                                    for c in p.children)
        return False
    return pred


_GO_STATEMENTS = {
    "expression_statement", "send_statement", "inc_statement",
    "dec_statement", "assignment_statement", "short_var_declaration",
    "var_declaration", "const_declaration", "type_declaration",
    "return_statement", "go_statement", "defer_statement", "if_statement",
    "for_statement", "expression_switch_statement", "type_switch_statement",
    "select_statement", "labeled_statement", "fallthrough_statement",
    "break_statement", "continue_statement", "goto_statement", "block",
    "empty_statement",
}


def _go_stmt(n):
    if not n.is_named or n.type not in _GO_STATEMENTS:
        return False
    if n.type == "block" and _parent_is(n, "function_declaration",
                                        "method_declaration", "func_literal",
                                        "if_statement", "for_statement"):
        return False
    return True


GO = {
    "program": _types("source_file"),
    "module": _types("source_file"),
    "namespace": _types("package_clause"),
    "import": _types("import_declaration"),
    "export": _never,
    "declaration": _types("function_declaration", "method_declaration",
                          "var_declaration", "const_declaration",
                          "type_declaration", "short_var_declaration"),
    "definition": _types("function_declaration", "method_declaration",
                         "type_declaration"),
    "variable_declaration": _types("var_declaration", "short_var_declaration"),
    "constant_declaration": _types("const_declaration"),
    "type_declaration": _types("type_declaration"),
    "function_declaration": _types("function_declaration"),
    "method_declaration": _types("method_declaration", "method_elem",
                                 "method_spec"),
    "class_declaration": _never,
    "interface_declaration": _go_type_spec_of("interface_type"),
    "struct_declaration": _go_type_spec_of("struct_type"),
    "enum_declaration": _never,
    "field_declaration": _types("field_declaration"),
    "type": _types("type_identifier", "qualified_type", "generic_type",
                   "pointer_type", "slice_type", "array_type", "map_type",
                   "channel_type", "function_type", "struct_type",
                   "interface_type"),
    "generic_type": _types("generic_type"),
    "parameter": _types("parameter_declaration",
                        "variadic_parameter_declaration"),
    "argument": _named_child_of("argument_list"),
    "block": _types("block"),
    "statement": _go_stmt,
    "return_statement": _types("return_statement"),
    "throw_statement": _never,
    "break_statement": _types("break_statement"),
    "continue_statement": _types("continue_statement"),
    "if_statement": _types("if_statement"),
    "else_clause": _field_child_of(("if_statement",), "alternative"),
    "switch_statement": _types("expression_switch_statement",
                               "type_switch_statement", "select_statement"),
    "case_clause": _types("expression_case", "default_case", "type_case",
                          "communication_case"),
    "for_statement": _types("for_statement"),
    "while_statement": _never,
    "do_while_statement": _never,
    "try_statement": _never,
    "catch_clause": _never,
    "finally_clause": _never,
    "expression": _types("expression_statement"),
    "assignment_expression": _types("assignment_statement",
                                    "short_var_declaration"),
    "call_expression": _types("call_expression"),
    "member_expression": _types("selector_expression"),
    "subscript_expression": _types("index_expression"),
    "binary_expression": _types("binary_expression"),
    "unary_expression": _types("unary_expression"),
    "conditional_expression": _never,
    "string_literal": _types("interpreted_string_literal",
                             "raw_string_literal"),
    "numeric_literal": _types("int_literal", "float_literal",
                              "imaginary_literal"),
    "boolean_literal": _types("true", "false"),
    "null_literal": _types("nil"),
    "array_literal": lambda n: n.type == "composite_literal" and (
        lambda t: t is not None and t.type in ("slice_type", "array_type",
                                               "implicit_length_array_type")
    )(n.child_by_field_name("type")),
    "object_literal": lambda n: n.type == "composite_literal" and (
        lambda t: t is None or t.type not in ("slice_type", "array_type",
                                              "implicit_length_array_type")
    )(n.child_by_field_name("type")),
    "annotation": _never,
    "decorator": _never,
    "attribute": _never,
    "access_modifier": _never,
    "operator": _operator,
    "identifier": _types("identifier", "field_identifier", "type_identifier",
                         "package_identifier"),
    "comment": _types("comment"),
}
GO["literal"] = _any(GO["string_literal"], GO["numeric_literal"],
                     GO["boolean_literal"], GO["null_literal"],
                     _types("rune_literal"))


# ------------------------------------------------------------- haskell
def _hs_is_value_decl(n):
    if not n.is_named:
        return False
    if n.type == "bind":
        return True
    if n.type == "function":
        return n.child_by_field_name("result") is None and \
            _parent_is(n, "declarations", "class_declarations",
                       "instance_declarations", "local_binds", "where")
    return False


def _hs_in_class(n):
    return _parent_is(n, "class_declarations", "instance_declarations")


def _hs_function(n):
    if not _hs_is_value_decl(n) or _hs_in_class(n):
        return False
    return n.type == "function" or n.type == "bind"


_HS_TYPE_DECL = ("data_type", "newtype", "type_synomym", "type_family",
                 "data_family", "class")
_HS_STRING = _types("string")
_HS_NUM = _types("integer", "float")
_HS_BOOL = lambda n: n.is_named and n.type == "constructor" and n.text in (b"True", b"False")

HASKELL = {
    "program": _types("haskell"),
    "module": _types("haskell"),
    "namespace": _types("header"),
    "import": _types("import"),
    "export": _types("export"),
    "declaration": lambda n: n.is_named and _parent_is(
        n, "declarations", "class_declarations", "instance_declarations",
        "local_binds") and n.type not in ("comment", "haddock", "pragma"),
    "definition": lambda n: _hs_is_value_decl(n) or (n.is_named and n.type in (
        "data_type", "newtype", "class", "instance")),
    "variable_declaration": _types("bind"),
    "constant_declaration": _never,
    "type_declaration": _types(*_HS_TYPE_DECL),
    "function_declaration": _hs_function,
    "method_declaration": lambda n: _hs_is_value_decl(n) and _hs_in_class(n)
    or (n.type == "signature" and _parent_is(n, "class_declarations")),
    "class_declaration": _types("class"),
    "interface_declaration": _types("class"),
    "struct_declaration": _types("data_type", "newtype"),
    "enum_declaration": _never,
    "field_declaration": lambda n: n.type == "field" and _parent_is(n, "fields"),
    "type": lambda n: n.type == "name" or (n.is_named and
        n.type in ("apply", "function", "tuple", "list")
        and n.parent is not None and n.parent.type in (
            "signature", "type_synomym", "field", "function", "apply")
        and n.child_by_field_name("argument") is not None
        and n.child_by_field_name("constructor") is not None),
    "generic_type": lambda n: n.is_named and n.type == "apply" and \
        n.child_by_field_name("constructor") is not None,
    "parameter": _named_child_of("patterns"),
    "argument": _field_child_of(("apply",), "argument"),
    "block": _types("do"),
    "statement": lambda n: n.is_named and _parent_is(n, "do") and n.type in (
        "exp", "bind", "let"),
    "return_statement": _never,
    "throw_statement": _never,
    "break_statement": _never,
    "continue_statement": _never,
    "if_statement": _types("conditional"),
    "else_clause": _field_child_of(("conditional",), "else"),
    "switch_statement": _types("case"),
    "case_clause": _types("alternative"),
    "for_statement": _never,
    "while_statement": _never,
    "do_while_statement": _never,
    "try_statement": _never,
    "catch_clause": _never,
    "finally_clause": _never,
    "expression": _types("exp"),
    "assignment_expression": _never,
    "call_expression": lambda n: n.is_named and n.type == "apply" and \
        n.child_by_field_name("function") is not None,
    "member_expression": _types("projection"),
    "subscript_expression": _never,
    "binary_expression": _types("infix"),
    "unary_expression": _types("negation"),
    "conditional_expression": _types("conditional"),
    "string_literal": _HS_STRING,
    "numeric_literal": _HS_NUM,
    "boolean_literal": _HS_BOOL,
    "null_literal": _never,
    "array_literal": _types("list"),
    "object_literal": _types("record"),
    "annotation": _types("pragma"),
    "decorator": _never,
    "attribute": _types("pragma"),
    "access_modifier": _never,
    "operator": _types("operator", "infix_id", "constructor_operator"),
    "identifier": _types("variable", "constructor", "name"),
    "comment": _types("comment", "haddock"),
}
HASKELL["literal"] = _any(_HS_STRING, _HS_NUM, _types("char"))

TABLES.update({"rust": RUST, "java": JAVA, "go": GO, "haskell": HASKELL})
