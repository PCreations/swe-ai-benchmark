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

# ------------------------------------------------------------------ rust


def _rs_in_impl(n):
    p = n.parent
    return p is not None and p.type == "declaration_list" and p.parent is not None \
        and p.parent.type in ("impl_item", "trait_item")


def _rs_is_function(n):
    return n.type in ("function_item", "function_signature_item") and not _rs_in_impl(n)


def _rs_is_method(n):
    return n.type in ("function_item", "function_signature_item") and _rs_in_impl(n)


def _rs_is_field(n):
    return n.type == "field_declaration" or (
        n.is_named and _parent_type(n) == "ordered_field_declaration_list"
        and n.type not in ("line_comment", "block_comment", "attribute_item",
                           "visibility_modifier"))


def _rs_is_type(n):
    if n.type in RS_TYPES:
        return True
    return n.is_named and _field_of(n) == "type" and _parent_type(n) not in (
        "type_item", "associated_type")


def _rs_is_operator(n):
    if n.is_named:
        return False
    return _field_of(n) == "operator"


RS_TYPES = {"primitive_type", "type_identifier", "generic_type", "scoped_type_identifier",
            "reference_type", "pointer_type", "array_type", "tuple_type", "unit_type",
            "function_type", "abstract_type", "dynamic_type", "never_type",
            "bounded_type", "qualified_type", "bracketed_type"}
RS_STATEMENTS = {"expression_statement", "let_declaration", "empty_statement",
                 "function_item", "struct_item", "enum_item", "union_item", "impl_item",
                 "trait_item", "mod_item", "use_declaration", "const_item", "static_item",
                 "type_item", "macro_definition", "extern_crate_declaration",
                 "foreign_mod_item", "function_signature_item", "attribute_item",
                 "inner_attribute_item"}
RS_LITERALS = {"string_literal", "raw_string_literal", "char_literal", "integer_literal",
               "float_literal", "boolean_literal", "negative_literal", "array_expression",
               "struct_expression", "tuple_expression", "unit_expression"}
RS_EXPRESSIONS = {
    "assignment_expression", "compound_assignment_expr", "binary_expression",
    "unary_expression", "call_expression", "macro_invocation", "field_expression",
    "index_expression", "if_expression", "match_expression", "while_expression",
    "loop_expression", "for_expression", "closure_expression", "block",
    "return_expression", "break_expression", "continue_expression", "await_expression",
    "try_expression", "reference_expression", "type_cast_expression", "range_expression",
    "parenthesized_expression", "unsafe_block", "async_block", "const_block",
    "try_block", "gen_block", "yield_expression", "generic_function",
} | RS_LITERALS
_rs_items = ("function_item", "function_signature_item", "struct_item", "enum_item",
             "union_item", "impl_item", "trait_item", "mod_item", "const_item",
             "static_item", "type_item", "let_declaration", "macro_definition",
             "associated_type", "field_declaration")

RUST = {
    "program": _types("source_file"),
    "module": _types("source_file", "mod_item"),
    "namespace": _types("mod_item"),
    "import": _types("use_declaration", "extern_crate_declaration"),
    "declaration": _types(*_rs_items),
    "definition": _types("function_item", "struct_item", "enum_item", "union_item",
                         "impl_item", "trait_item", "mod_item", "macro_definition"),
    "variable_declaration": _types("let_declaration", "static_item"),
    "constant_declaration": _types("const_item"),
    "type_declaration": _types("type_item", "associated_type"),
    "function_declaration": _rs_is_function,
    "method_declaration": _rs_is_method,
    "class_declaration": _types("impl_item"),
    "interface_declaration": _types("trait_item"),
    "struct_declaration": _types("struct_item"),
    "enum_declaration": _types("enum_item"),
    "field_declaration": _rs_is_field,
    "type": _rs_is_type,
    "generic_type": _types("generic_type", "generic_type_with_turbofish"),
    "parameter": _types("parameter", "self_parameter", "variadic_parameter"),
    "argument": _in_named_list({"arguments"}),
    "block": _types("block"),
    "statement": _types(*RS_STATEMENTS),
    "return_statement": _types("return_expression"),
    "break_statement": _types("break_expression"),
    "continue_statement": _types("continue_expression"),
    "if_statement": _types("if_expression"),
    "else_clause": _types("else_clause"),
    "switch_statement": _types("match_expression"),
    "case_clause": _types("match_arm"),
    "for_statement": _types("for_expression"),
    "while_statement": _types("while_expression", "loop_expression"),
    "expression": _types(*RS_EXPRESSIONS),
    "assignment_expression": _types("assignment_expression", "compound_assignment_expr"),
    "call_expression": _types("call_expression", "macro_invocation"),
    "member_expression": _types("field_expression"),
    "subscript_expression": _types("index_expression"),
    "binary_expression": _types("binary_expression"),
    "unary_expression": _types("unary_expression", "reference_expression"),
    "literal": _types(*RS_LITERALS),
    "string_literal": _types("string_literal", "raw_string_literal", "char_literal"),
    "numeric_literal": _types("integer_literal", "float_literal"),
    "boolean_literal": _types("boolean_literal"),
    "array_literal": _types("array_expression"),
    "object_literal": _types("struct_expression"),
    "annotation": _types("attribute_item", "inner_attribute_item"),
    "attribute": _types("attribute_item", "inner_attribute_item"),
    "access_modifier": _types("visibility_modifier"),
    "operator": _rs_is_operator,
    "identifier": _types("identifier", "field_identifier", "type_identifier",
                         "shorthand_field_identifier"),
    "comment": _types("line_comment", "block_comment"),
}

# ------------------------------------------------------------------ java


def _java_has_modifier(n, word):
    for c in n.children:
        if c.type == "modifiers":
            return any(m.type == word for m in c.children)
    return False


def _java_is_const(n):
    if n.type == "constant_declaration":
        return True
    if n.type in ("field_declaration", "local_variable_declaration"):
        return _java_has_modifier(n, "final")
    return False


def _java_is_type(n):
    if n.type in JAVA_TYPES:
        return True
    return n.is_named and _field_of(n) == "type"


def _java_is_operator(n):
    if n.is_named:
        return False
    return _field_of(n) == "operator"


JAVA_TYPES = {"integral_type", "floating_point_type", "boolean_type", "void_type",
              "type_identifier", "scoped_type_identifier", "generic_type", "array_type",
              "annotated_type"}
JAVA_STATEMENTS = {
    "expression_statement", "local_variable_declaration", "return_statement",
    "throw_statement", "break_statement", "continue_statement", "if_statement",
    "switch_expression", "for_statement", "enhanced_for_statement", "while_statement",
    "do_statement", "try_statement", "try_with_resources_statement", "block",
    "labeled_statement", "synchronized_statement", "assert_statement",
    "yield_statement", "local_class_declaration",
}
JAVA_LITERALS = {"string_literal", "character_literal", "decimal_integer_literal",
                 "hex_integer_literal", "octal_integer_literal", "binary_integer_literal",
                 "decimal_floating_point_literal", "hex_floating_point_literal", "true",
                 "false", "null_literal", "class_literal", "array_initializer"}
JAVA_EXPRESSIONS = {
    "assignment_expression", "binary_expression", "instanceof_expression",
    "lambda_expression", "ternary_expression", "update_expression", "unary_expression",
    "cast_expression", "switch_expression", "method_invocation", "field_access",
    "array_access", "object_creation_expression", "array_creation_expression",
    "parenthesized_expression", "method_reference", "this", "template_expression",
} | JAVA_LITERALS
_java_decls = ("class_declaration", "interface_declaration", "enum_declaration",
               "record_declaration", "annotation_type_declaration", "method_declaration",
               "constructor_declaration", "compact_constructor_declaration",
               "field_declaration", "constant_declaration", "local_variable_declaration",
               "annotation_type_element_declaration")

JAVA = {
    "program": _types("program"),
    "module": _types("program", "module_declaration"),
    "namespace": _types("package_declaration"),
    "import": _types("import_declaration"),
    "declaration": _types(*_java_decls),
    "definition": _types("class_declaration", "interface_declaration", "enum_declaration",
                         "record_declaration", "annotation_type_declaration",
                         "method_declaration", "constructor_declaration"),
    "variable_declaration": _types("local_variable_declaration", "field_declaration"),
    "constant_declaration": _java_is_const,
    "type_declaration": _types("class_declaration", "interface_declaration",
                               "enum_declaration", "record_declaration",
                               "annotation_type_declaration"),
    "method_declaration": _types("method_declaration", "constructor_declaration",
                                 "compact_constructor_declaration"),
    "class_declaration": _types("class_declaration", "record_declaration"),
    "interface_declaration": _types("interface_declaration", "annotation_type_declaration"),
    "enum_declaration": _types("enum_declaration"),
    "field_declaration": _types("field_declaration", "constant_declaration"),
    "type": _java_is_type,
    "generic_type": _types("generic_type"),
    "parameter": _types("formal_parameter", "spread_parameter", "receiver_parameter",
                        "catch_formal_parameter"),
    "argument": _in_named_list({"argument_list"}),
    "block": _types("block", "constructor_body"),
    "statement": _types(*JAVA_STATEMENTS),
    "return_statement": _types("return_statement"),
    "throw_statement": _types("throw_statement"),
    "break_statement": _types("break_statement"),
    "continue_statement": _types("continue_statement"),
    "if_statement": _types("if_statement"),
    "switch_statement": _types("switch_expression"),
    "case_clause": _types("switch_block_statement_group", "switch_rule"),
    "for_statement": _types("for_statement", "enhanced_for_statement"),
    "while_statement": _types("while_statement"),
    "do_while_statement": _types("do_statement"),
    "try_statement": _types("try_statement", "try_with_resources_statement"),
    "catch_clause": _types("catch_clause"),
    "finally_clause": _types("finally_clause"),
    "expression": _types(*JAVA_EXPRESSIONS),
    "assignment_expression": _types("assignment_expression"),
    "call_expression": _types("method_invocation"),
    "member_expression": _types("field_access"),
    "subscript_expression": _types("array_access"),
    "binary_expression": _types("binary_expression"),
    "unary_expression": _types("unary_expression", "update_expression"),
    "conditional_expression": _types("ternary_expression"),
    "literal": _types(*JAVA_LITERALS),
    "string_literal": _types("string_literal", "character_literal"),
    "numeric_literal": _types("decimal_integer_literal", "hex_integer_literal",
                              "octal_integer_literal", "binary_integer_literal",
                              "decimal_floating_point_literal", "hex_floating_point_literal"),
    "boolean_literal": _types("true", "false"),
    "null_literal": _types("null_literal"),
    "array_literal": _types("array_initializer"),
    "annotation": _types("annotation", "marker_annotation"),
    "decorator": _types("annotation", "marker_annotation"),
    "access_modifier": lambda n: (not n.is_named and _parent_type(n) == "modifiers"
                                  and n.type in ("public", "private", "protected")),
    "operator": _java_is_operator,
    "identifier": _types("identifier", "type_identifier"),
    "comment": _types("line_comment", "block_comment"),
}

# -------------------------------------------------------------------- go


def _go_is_type(n):
    if n.type in GO_TYPES:
        return True
    return n.is_named and _field_of(n) == "type" and _parent_type(n) not in (
        "type_spec", "type_alias")


def _go_is_operator(n):
    if n.is_named:
        return False
    return _field_of(n) == "operator"


def _go_type_spec_kind(kind):
    def pred(n):
        if n.type != "type_spec":
            return False
        t = n.child_by_field_name("type")
        return t is not None and t.type == kind
    return pred


GO_TYPES = {"type_identifier", "qualified_type", "pointer_type", "array_type",
            "implicit_length_array_type", "slice_type", "map_type", "channel_type",
            "function_type", "struct_type", "interface_type", "generic_type",
            "parenthesized_type", "negated_type"}
GO_STATEMENTS = {
    "expression_statement", "send_statement", "inc_statement", "dec_statement",
    "assignment_statement", "short_var_declaration", "return_statement",
    "go_statement", "defer_statement", "if_statement", "for_statement",
    "expression_switch_statement", "type_switch_statement", "select_statement",
    "labeled_statement", "fallthrough_statement", "break_statement",
    "continue_statement", "goto_statement", "block", "empty_statement",
    "var_declaration", "const_declaration", "type_declaration",
}
GO_LITERALS = {"interpreted_string_literal", "raw_string_literal", "rune_literal",
               "int_literal", "float_literal", "imaginary_literal", "true", "false", "nil",
               "composite_literal", "func_literal", "iota"}
GO_EXPRESSIONS = {
    "binary_expression", "unary_expression", "call_expression", "selector_expression",
    "index_expression", "slice_expression", "type_assertion_expression",
    "type_conversion_expression", "type_instantiation_expression",
    "parenthesized_expression",
} | GO_LITERALS

GO = {
    "program": _types("source_file"),
    "module": _types("source_file"),
    "namespace": _types("package_clause"),
    "import": _types("import_declaration"),
    "declaration": _types("function_declaration", "method_declaration", "var_declaration",
                          "const_declaration", "type_declaration", "short_var_declaration"),
    "definition": _types("function_declaration", "method_declaration", "type_declaration"),
    "variable_declaration": _types("var_declaration", "short_var_declaration"),
    "constant_declaration": _types("const_declaration"),
    "type_declaration": _types("type_declaration"),
    "function_declaration": _types("function_declaration"),
    "method_declaration": _types("method_declaration", "method_elem"),
    "interface_declaration": _go_type_spec_kind("interface_type"),
    "struct_declaration": _go_type_spec_kind("struct_type"),
    "field_declaration": _types("field_declaration"),
    "type": _go_is_type,
    "generic_type": _types("generic_type"),
    "parameter": _types("parameter_declaration", "variadic_parameter_declaration"),
    "argument": _in_named_list({"argument_list"}),
    "block": _types("block"),
    "statement": _types(*GO_STATEMENTS),
    "return_statement": _types("return_statement"),
    "break_statement": _types("break_statement"),
    "continue_statement": _types("continue_statement"),
    "if_statement": _types("if_statement"),
    "switch_statement": _types("expression_switch_statement", "type_switch_statement",
                               "select_statement"),
    "case_clause": _types("expression_case", "type_case", "default_case",
                          "communication_case"),
    "for_statement": _types("for_statement"),
    "expression": _types(*GO_EXPRESSIONS),
    "assignment_expression": _types("assignment_statement", "short_var_declaration"),
    "call_expression": _types("call_expression"),
    "member_expression": _types("selector_expression"),
    "subscript_expression": _types("index_expression", "slice_expression"),
    "binary_expression": _types("binary_expression"),
    "unary_expression": _types("unary_expression", "inc_statement", "dec_statement"),
    "literal": _types(*GO_LITERALS),
    "string_literal": _types("interpreted_string_literal", "raw_string_literal",
                             "rune_literal"),
    "numeric_literal": _types("int_literal", "float_literal", "imaginary_literal"),
    "boolean_literal": _types("true", "false"),
    "null_literal": _types("nil"),
    "object_literal": _types("composite_literal"),
    "operator": _go_is_operator,
    "identifier": _types("identifier", "field_identifier", "type_identifier",
                         "package_identifier"),
    "comment": _types("comment"),
}

# --------------------------------------------------------------- haskell


def _hs_in_class(n):
    p = n.parent
    return p is not None and p.type in ("class_declarations", "instance_declarations")


def _hs_is_function(n):
    return n.type in ("function", "bind") and not _hs_in_class(n) \
        and _parent_type(n) == "declarations"


def _hs_is_method(n):
    return n.type in ("function", "bind", "signature") and _hs_in_class(n)


def _hs_is_operator(n):
    return n.type in ("operator", "constructor_operator") or (
        not n.is_named and _field_of(n) == "operator")


HS_LITERALS = {"integer", "float", "char", "string", "list", "tuple", "unit",
               "empty_list"}
HS_EXPRESSIONS = {"apply", "infix", "negation", "lambda", "lambda_case", "let_in",
                  "conditional", "multi_way_if", "case", "do", "list_comprehension",
                  "arithmetic_sequence", "left_section", "right_section", "parens",
                  "record", "projection", "annotated", "quasiquote", "splice"} | HS_LITERALS

HASKELL = {
    "program": _types("haskell"),
    "module": _types("haskell"),
    "namespace": _types("header"),
    "import": _types("import"),
    "export": _types("exports"),
    "declaration": lambda n: n.is_named and _parent_type(n) in (
        "declarations", "class_declarations", "instance_declarations", "local_binds")
        and n.type not in ("comment", "haddock", "pragma", "cpp"),
    "definition": _types("function", "bind", "data_type", "newtype", "class", "instance",
                         "type_synomym", "type_family"),
    "variable_declaration": lambda n: n.type == "bind" and _parent_type(n) == "local_binds",
    "type_declaration": _types("type_synomym", "type_family", "data_family",
                               "type_instance", "data_instance"),
    "function_declaration": _hs_is_function,
    "method_declaration": _hs_is_method,
    "class_declaration": _types("class"),
    "interface_declaration": _types("class"),
    "struct_declaration": _types("data_type", "newtype"),
    "enum_declaration": _types("data_type"),
    "field_declaration": _types("field"),
    "type": lambda n: n.is_named and _field_of(n) == "type",
    "parameter": lambda n: (n.is_named and _field_of(n) == "patterns")
        or (n.is_named and _parent_type(n) == "patterns"),
    "argument": lambda n: n.is_named and _field_of(n) == "argument",
    "block": _types("do"),
    "statement": lambda n: n.is_named and _parent_type(n) == "do"
        and n.type not in ("comment", "haddock"),
    "if_statement": _types("conditional", "multi_way_if"),
    "switch_statement": _types("case", "lambda_case"),
    "case_clause": _types("alternative"),
    "expression": _types(*HS_EXPRESSIONS),
    "call_expression": _types("apply"),
    "member_expression": _types("projection", "qualified"),
    "binary_expression": _types("infix"),
    "unary_expression": _types("negation"),
    "conditional_expression": _types("conditional"),
    "literal": _types(*HS_LITERALS),
    "string_literal": _types("string", "char"),
    "numeric_literal": _types("integer", "float"),
    "boolean_literal": lambda n: n.type == "constructor" and n.text in (b"True", b"False"),
    "array_literal": _types("list"),
    "object_literal": _types("record"),
    "annotation": _types("signature", "annotated"),
    "attribute": _types("pragma"),
    "operator": _hs_is_operator,
    "identifier": _types("variable", "constructor", "name", "field_name", "module_id"),
    "comment": _types("comment", "haddock"),
}

LANG_TABLE = {"python": PYTHON, "javascript": JAVASCRIPT, "cpp": CPP, "rust": RUST,
              "java": JAVA, "go": GO, "haskell": HASKELL}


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
