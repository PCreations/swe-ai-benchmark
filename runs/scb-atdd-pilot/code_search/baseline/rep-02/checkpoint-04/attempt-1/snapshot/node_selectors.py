"""Language-agnostic node-type selectors mapped onto tree-sitter grammars."""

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


def _parent_type(n):
    p = n.parent
    return p.type if p is not None else None


def _field_of(n):
    """Field name under which n hangs in its parent (or None)."""
    p = n.parent
    if p is None:
        return None
    for i, c in enumerate(p.children):
        if c.id == n.id:
            return p.field_name_for_child(i)
    return None


def _in_named_list(list_types):
    def pred(n):
        return (n.is_named and not n.is_extra and n.type != "comment"
                and _parent_type(n) in list_types)
    return pred


def _types(*ts):
    s = set(ts)
    return lambda n: n.is_named and n.type in s


def _any(*preds):
    return lambda n: any(p(n) for p in preds)


def _is_operator(n):
    if n.is_named and n.type not in ("operator_name",):
        return False
    if n.type == "operator_name":
        return True
    f = _field_of(n)
    return f in ("operator", "operators")


# ---------------------------------------------------------------- python

def _py_in_class(n):
    p = n.parent
    if p is not None and p.type == "decorated_definition":
        p = p.parent
    return (p is not None and p.type == "block" and p.parent is not None
            and p.parent.type == "class_definition")


def _py_assignment_target_names(n):
    left = n.child_by_field_name("left")
    return left


def _py_is_var_assign(n):
    return n.type == "assignment" and _parent_type(n) == "expression_statement"


def _py_is_const(n):
    if not _py_is_var_assign(n):
        return False
    left = n.child_by_field_name("left")
    if left is None or left.type != "identifier":
        return False
    name = left.text.decode("utf-8", "replace")
    return name.upper() == name and any(c.isalpha() for c in name)


def _py_is_field(n):
    if not _py_is_var_assign(n):
        return False
    stmt = n.parent
    blk = stmt.parent
    return (blk is not None and blk.type == "block" and blk.parent is not None
            and blk.parent.type == "class_definition")


def _py_is_var(n):
    return _py_is_var_assign(n) and not _py_is_field(n)


def _py_is_function(n):
    return n.type == "function_definition" and not _py_in_class(n)


def _py_is_method(n):
    return n.type == "function_definition" and _py_in_class(n)


def _py_is_annotation(n):
    return n.type == "type" and _field_of(n) in ("type", "return_type")


PY_STATEMENTS = {
    "expression_statement", "return_statement", "raise_statement", "break_statement",
    "continue_statement", "pass_statement", "import_statement",
    "import_from_statement", "future_import_statement", "assert_statement",
    "delete_statement", "global_statement", "nonlocal_statement", "exec_statement",
    "print_statement", "type_alias_statement", "if_statement", "for_statement",
    "while_statement", "try_statement", "with_statement", "match_statement",
    "function_definition", "class_definition", "decorated_definition",
}
PY_LITERALS = {"string", "concatenated_string", "integer", "float", "true", "false",
               "none", "list", "dictionary", "set", "tuple", "ellipsis"}
PY_EXPRESSIONS = {
    "comparison_operator", "not_operator", "boolean_operator", "lambda",
    "conditional_expression", "named_expression", "await", "attribute",
    "binary_operator", "call", "generator_expression", "list_comprehension",
    "dictionary_comprehension", "set_comprehension", "parenthesized_expression",
    "subscript", "unary_operator", "list_splat", "dictionary_splat", "assignment",
    "augmented_assignment", "yield",
} | PY_LITERALS

_py_decl = _any(_py_is_var, _py_is_const, _types("type_alias_statement"),
                _types("function_definition", "class_definition"), _py_is_field)

PYTHON = {
    "program": _types("module"),
    "module": _types("module"),
    "import": _types("import_statement", "import_from_statement", "future_import_statement"),
    "declaration": _py_decl,
    "definition": _types("function_definition", "class_definition"),
    "variable_declaration": _py_is_var,
    "constant_declaration": _py_is_const,
    "type_declaration": _types("type_alias_statement"),
    "function_declaration": _py_is_function,
    "method_declaration": _py_is_method,
    "class_declaration": _types("class_definition"),
    "field_declaration": _py_is_field,
    "type": _types("type"),
    "generic_type": _types("generic_type"),
    "parameter": _in_named_list({"parameters", "lambda_parameters"}),
    "argument": _in_named_list({"argument_list"}),
    "block": _types("block"),
    "statement": _types(*PY_STATEMENTS),
    "return_statement": _types("return_statement"),
    "throw_statement": _types("raise_statement"),
    "break_statement": _types("break_statement"),
    "continue_statement": _types("continue_statement"),
    "if_statement": _types("if_statement"),
    "else_clause": _types("else_clause"),
    "switch_statement": _types("match_statement"),
    "case_clause": _types("case_clause"),
    "for_statement": _types("for_statement"),
    "while_statement": _types("while_statement"),
    "try_statement": _types("try_statement"),
    "catch_clause": _types("except_clause", "except_group_clause"),
    "finally_clause": _types("finally_clause"),
    "expression": _types(*PY_EXPRESSIONS),
    "assignment_expression": _types("assignment", "augmented_assignment", "named_expression"),
    "call_expression": _types("call"),
    "member_expression": _types("attribute"),
    "subscript_expression": _types("subscript"),
    "binary_expression": _types("binary_operator", "boolean_operator", "comparison_operator"),
    "unary_expression": _types("unary_operator", "not_operator"),
    "conditional_expression": _types("conditional_expression"),
    "literal": _types(*PY_LITERALS),
    "string_literal": _types("string", "concatenated_string"),
    "numeric_literal": _types("integer", "float"),
    "boolean_literal": _types("true", "false"),
    "null_literal": _types("none"),
    "array_literal": _types("list"),
    "object_literal": _types("dictionary"),
    "annotation": _py_is_annotation,
    "decorator": _types("decorator"),
    "operator": _is_operator,
    "identifier": _types("identifier"),
    "comment": _types("comment"),
}

# ------------------------------------------------------------ javascript


def _js_is_const(n):
    return (n.type == "lexical_declaration" and n.child_count > 0
            and n.children[0].type == "const")


def _js_is_param(n):
    if not n.is_named or n.is_extra or n.type == "comment":
        return False
    pt = _parent_type(n)
    if pt == "formal_parameters":
        return True
    return pt == "arrow_function" and _field_of(n) == "parameter"


JS_STATEMENTS = {
    "expression_statement", "return_statement", "throw_statement", "break_statement",
    "continue_statement", "if_statement", "switch_statement", "for_statement",
    "for_in_statement", "while_statement", "do_statement", "try_statement",
    "with_statement", "labeled_statement", "debugger_statement", "empty_statement",
    "statement_block", "import_statement", "export_statement", "lexical_declaration",
    "variable_declaration", "function_declaration", "generator_function_declaration",
    "class_declaration",
}
JS_LITERALS = {"string", "template_string", "number", "true", "false", "null",
               "undefined", "regex", "array", "object"}
JS_EXPRESSIONS = {
    "assignment_expression", "augmented_assignment_expression", "await_expression",
    "binary_expression", "call_expression", "member_expression", "subscript_expression",
    "unary_expression", "update_expression", "ternary_expression", "new_expression",
    "yield_expression", "arrow_function", "function_expression", "generator_function",
    "class", "parenthesized_expression", "sequence_expression", "this", "super",
    "jsx_element", "jsx_self_closing_element", "meta_property",
} | JS_LITERALS

JAVASCRIPT = {
    "program": _types("program"),
    "module": _types("program"),
    "import": _types("import_statement"),
    "export": _types("export_statement"),
    "declaration": _types("lexical_declaration", "variable_declaration",
                          "function_declaration", "generator_function_declaration",
                          "class_declaration", "method_definition", "field_definition"),
    "definition": _types("function_declaration", "generator_function_declaration",
                         "class_declaration", "method_definition", "field_definition"),
    "variable_declaration": _types("lexical_declaration", "variable_declaration"),
    "constant_declaration": _js_is_const,
    "function_declaration": _types("function_declaration", "generator_function_declaration"),
    "method_declaration": _types("method_definition"),
    "class_declaration": _types("class_declaration"),
    "field_declaration": _types("field_definition"),
    "parameter": _js_is_param,
    "argument": _in_named_list({"arguments"}),
    "block": _types("statement_block"),
    "statement": _types(*JS_STATEMENTS),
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
    "expression": _types(*JS_EXPRESSIONS),
    "assignment_expression": _types("assignment_expression", "augmented_assignment_expression"),
    "call_expression": _types("call_expression"),
    "member_expression": _types("member_expression"),
    "subscript_expression": _types("subscript_expression"),
    "binary_expression": _types("binary_expression"),
    "unary_expression": _types("unary_expression", "update_expression"),
    "conditional_expression": _types("ternary_expression"),
    "literal": _types(*JS_LITERALS),
    "string_literal": _types("string", "template_string"),
    "numeric_literal": _types("number"),
    "boolean_literal": _types("true", "false"),
    "null_literal": _types("null"),
    "array_literal": _types("array"),
    "object_literal": _types("object"),
    "decorator": _types("decorator"),
    "attribute": _types("jsx_attribute"),
    "operator": _is_operator,
    "identifier": _types("identifier", "property_identifier", "shorthand_property_identifier",
                         "shorthand_property_identifier_pattern",
                         "private_property_identifier"),
    "comment": _types("comment", "html_comment"),
}

# ------------------------------------------------------------------- cpp


def _cpp_has_func_declarator(n):
    for i, c in enumerate(n.children):
        if n.field_name_for_child(i) != "declarator":
            continue
        d = c
        while d is not None:
            if d.type == "function_declarator":
                return True
            if d.type in ("pointer_declarator", "reference_declarator",
                          "parenthesized_declarator", "attributed_declarator"):
                nxt = d.child_by_field_name("declarator")
                if nxt is None:
                    nxt = next((x for x in d.named_children if x.type.endswith("declarator")), None)
                d = nxt
                continue
            break
    return False


def _cpp_in_class(n):
    p = n.parent
    if p is not None and p.type == "template_declaration":
        p = p.parent
    return p is not None and p.type == "field_declaration_list"


def _cpp_is_function(n):
    if n.type == "function_definition":
        return not _cpp_in_class(n)
    if n.type == "declaration":
        return _cpp_has_func_declarator(n) and not _cpp_in_class(n)
    return False


def _cpp_is_method(n):
    if n.type == "function_definition":
        return _cpp_in_class(n)
    if n.type == "field_declaration":
        return _cpp_has_func_declarator(n)
    if n.type == "declaration":
        return _cpp_has_func_declarator(n) and _cpp_in_class(n)
    return False


def _cpp_is_var(n):
    return n.type == "declaration" and not _cpp_has_func_declarator(n) and any(
        n.field_name_for_child(i) == "declarator" for i in range(n.child_count))


def _cpp_is_const(n):
    if not _cpp_is_var(n):
        return False
    for c in n.children:
        if c.type == "type_qualifier" and c.text in (b"const", b"constexpr", b"constinit"):
            return True
        if c.type == "storage_class_specifier" and c.text == b"constexpr":
            return True
    return False


def _cpp_is_field(n):
    return n.type == "field_declaration" and not _cpp_has_func_declarator(n)


def _with_body(*ts):
    s = set(ts)
    return lambda n: n.is_named and n.type in s and n.child_by_field_name("body") is not None


CPP_TYPES = {"primitive_type", "type_identifier", "sized_type_specifier", "template_type",
             "auto", "placeholder_type_specifier", "type_descriptor", "decltype"}


def _cpp_is_type(n):
    if n.type in CPP_TYPES:
        return True
    return (n.is_named and _field_of(n) == "type"
            and _parent_type(n) not in ("template_declaration",))


CPP_STATEMENTS = {
    "expression_statement", "return_statement", "throw_statement", "break_statement",
    "continue_statement", "if_statement", "switch_statement", "case_statement",
    "for_statement", "for_range_loop", "while_statement", "do_statement",
    "try_statement", "compound_statement", "labeled_statement", "goto_statement",
    "co_return_statement", "co_yield_statement", "attributed_statement",
    "seh_try_statement", "seh_leave_statement",
}
CPP_LITERALS = {"string_literal", "raw_string_literal", "concatenated_string",
                "char_literal", "number_literal", "true", "false", "null",
                "user_defined_literal", "initializer_list"}
CPP_EXPRESSIONS = {
    "assignment_expression", "binary_expression", "call_expression", "field_expression",
    "subscript_expression", "unary_expression", "update_expression",
    "pointer_expression", "conditional_expression", "cast_expression",
    "sizeof_expression", "alignof_expression", "new_expression", "delete_expression",
    "lambda_expression", "parenthesized_expression", "comma_expression",
    "compound_literal_expression", "co_await_expression", "fold_expression",
    "this", "requires_expression", "generic_expression", "offsetof_expression",
} | CPP_LITERALS

_cpp_class = _with_body("class_specifier")
_cpp_struct = _with_body("struct_specifier")
_cpp_enum = _with_body("enum_specifier")

CPP = {
    "program": _types("translation_unit"),
    "module": _types("translation_unit"),
    "namespace": _types("namespace_definition"),
    "import": _types("preproc_include", "using_declaration"),
    "declaration": _any(_types("declaration", "field_declaration", "function_definition",
                               "type_definition", "alias_declaration", "template_declaration"),
                        _with_body("class_specifier", "struct_specifier", "enum_specifier",
                                   "union_specifier")),
    "definition": _any(_types("function_definition", "namespace_definition",
                              "concept_definition"),
                       _with_body("class_specifier", "struct_specifier", "enum_specifier",
                                  "union_specifier")),
    "variable_declaration": _cpp_is_var,
    "constant_declaration": _cpp_is_const,
    "type_declaration": _types("type_definition", "alias_declaration"),
    "function_declaration": _cpp_is_function,
    "method_declaration": _cpp_is_method,
    "class_declaration": _cpp_class,
    "struct_declaration": _cpp_struct,
    "enum_declaration": _cpp_enum,
    "field_declaration": _cpp_is_field,
    "type": _cpp_is_type,
    "generic_type": _types("template_type"),
    "parameter": _types("parameter_declaration", "optional_parameter_declaration",
                        "variadic_parameter_declaration"),
    "argument": _in_named_list({"argument_list"}),
    "block": _types("compound_statement"),
    "statement": _types(*CPP_STATEMENTS),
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
    "finally_clause": _types("seh_finally_clause"),
    "expression": _types(*CPP_EXPRESSIONS),
    "assignment_expression": _types("assignment_expression"),
    "call_expression": _types("call_expression"),
    "member_expression": _types("field_expression"),
    "subscript_expression": _types("subscript_expression"),
    "binary_expression": _types("binary_expression"),
    "unary_expression": _types("unary_expression", "update_expression", "pointer_expression"),
    "conditional_expression": _types("conditional_expression"),
    "literal": _types(*CPP_LITERALS),
    "string_literal": _types("string_literal", "raw_string_literal", "concatenated_string"),
    "numeric_literal": _types("number_literal"),
    "boolean_literal": _types("true", "false"),
    "null_literal": _types("null"),
    "array_literal": _types("initializer_list"),
    "attribute": _types("attribute"),
    "access_modifier": _types("access_specifier"),
    "operator": _is_operator,
    "identifier": _types("identifier", "field_identifier", "type_identifier",
                         "namespace_identifier"),
    "comment": _types("comment"),
}

LANG_TABLE = {"python": PYTHON, "javascript": JAVASCRIPT, "cpp": CPP}


def find_selector_matches(selector, lang, tree):
    """Yield (start_byte, end_byte) of matching nodes in pre-order."""
    pred = LANG_TABLE[lang].get(selector)
    if pred is None:
        return
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        if n.end_byte > n.start_byte and not n.is_missing and pred(n):
            yield n.start_byte, n.end_byte
        stack.extend(reversed(n.children))
