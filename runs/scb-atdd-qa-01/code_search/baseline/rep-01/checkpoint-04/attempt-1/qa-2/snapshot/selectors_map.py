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
