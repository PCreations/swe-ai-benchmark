"""Mapping of language-independent selector node types onto tree-sitter node types."""

SELECTORS = [
    "program", "module", "namespace", "import", "export", "declaration", "definition",
    "variable_declaration", "constant_declaration", "type_declaration", "function_declaration",
    "method_declaration", "class_declaration", "interface_declaration", "struct_declaration",
    "enum_declaration", "field_declaration", "type", "generic_type", "parameter", "argument",
    "block", "statement", "return_statement", "throw_statement", "break_statement",
    "continue_statement", "if_statement", "else_clause", "switch_statement", "case_clause",
    "for_statement", "while_statement", "do_while_statement", "try_statement", "catch_clause",
    "finally_clause", "expression", "assignment_expression", "call_expression",
    "member_expression", "subscript_expression", "binary_expression", "unary_expression",
    "conditional_expression", "literal", "string_literal", "numeric_literal", "boolean_literal",
    "null_literal", "array_literal", "object_literal", "annotation", "decorator", "attribute",
    "access_modifier", "operator", "identifier", "comment",
]
SELECTOR_SET = set(SELECTORS)


def _s(*names):
    return set(names)


# Direct type mappings: selector -> language -> set of tree-sitter node types
TYPES = {
    "program": {"python": _s("module"), "javascript": _s("program"), "cpp": _s("translation_unit")},
    "module": {"python": _s("module"), "javascript": _s("program"), "cpp": _s("translation_unit")},
    "namespace": {"python": _s(), "javascript": _s(), "cpp": _s("namespace_definition", "namespace_alias_definition")},
    "import": {"python": _s("import_statement", "import_from_statement", "future_import_statement"),
               "javascript": _s("import_statement"),
               "cpp": _s("preproc_include", "using_declaration")},
    "export": {"python": _s(), "javascript": _s("export_statement"), "cpp": _s()},
    "variable_declaration": {"python": _s(), "javascript": _s("lexical_declaration", "variable_declaration"),
                             "cpp": _s()},
    "type_declaration": {"python": _s("type_alias_statement"), "javascript": _s(),
                         "cpp": _s("type_definition", "alias_declaration")},
    "function_declaration": {"python": _s("function_definition"),
                             "javascript": _s("function_declaration", "generator_function_declaration"),
                             "cpp": _s("function_definition")},
    "method_declaration": {"python": _s(), "javascript": _s("method_definition"), "cpp": _s()},
    "class_declaration": {"python": _s("class_definition"), "javascript": _s("class_declaration"),
                          "cpp": _s("class_specifier")},
    "interface_declaration": {"python": _s(), "javascript": _s(), "cpp": _s()},
    "struct_declaration": {"python": _s(), "javascript": _s(), "cpp": _s("struct_specifier", "union_specifier")},
    "enum_declaration": {"python": _s(), "javascript": _s(), "cpp": _s("enum_specifier")},
    "field_declaration": {"python": _s(), "javascript": _s("field_definition"), "cpp": _s("field_declaration")},
    "type": {"python": _s("type"),
             "javascript": _s(),
             "cpp": _s("primitive_type", "type_identifier", "sized_type_specifier", "template_type",
                       "type_descriptor", "placeholder_type_specifier")},
    "generic_type": {"python": _s("generic_type"), "javascript": _s(), "cpp": _s("template_type")},
    "block": {"python": _s("block"), "javascript": _s("statement_block", "class_body"),
              "cpp": _s("compound_statement", "field_declaration_list", "declaration_list")},
    "return_statement": {"python": _s("return_statement"), "javascript": _s("return_statement"),
                         "cpp": _s("return_statement", "co_return_statement")},
    "throw_statement": {"python": _s("raise_statement"), "javascript": _s("throw_statement"),
                        "cpp": _s("throw_statement")},
    "break_statement": {"python": _s("break_statement"), "javascript": _s("break_statement"),
                        "cpp": _s("break_statement")},
    "continue_statement": {"python": _s("continue_statement"), "javascript": _s("continue_statement"),
                           "cpp": _s("continue_statement")},
    "if_statement": {"python": _s("if_statement"), "javascript": _s("if_statement"), "cpp": _s("if_statement")},
    "else_clause": {"python": _s("else_clause", "elif_clause"), "javascript": _s("else_clause"),
                    "cpp": _s("else_clause")},
    "switch_statement": {"python": _s("match_statement"), "javascript": _s("switch_statement"),
                         "cpp": _s("switch_statement")},
    "case_clause": {"python": _s("case_clause"), "javascript": _s("switch_case", "switch_default"),
                    "cpp": _s("case_statement")},
    "for_statement": {"python": _s("for_statement"), "javascript": _s("for_statement", "for_in_statement"),
                      "cpp": _s("for_statement", "for_range_loop")},
    "while_statement": {"python": _s("while_statement"), "javascript": _s("while_statement"),
                        "cpp": _s("while_statement")},
    "do_while_statement": {"python": _s(), "javascript": _s("do_statement"), "cpp": _s("do_statement")},
    "try_statement": {"python": _s("try_statement"), "javascript": _s("try_statement"),
                      "cpp": _s("try_statement", "seh_try_statement")},
    "catch_clause": {"python": _s("except_clause", "except_group_clause"), "javascript": _s("catch_clause"),
                     "cpp": _s("catch_clause", "seh_except_clause")},
    "finally_clause": {"python": _s("finally_clause"), "javascript": _s("finally_clause"),
                       "cpp": _s("seh_finally_clause")},
    "assignment_expression": {"python": _s("assignment", "augmented_assignment", "named_expression"),
                              "javascript": _s("assignment_expression", "augmented_assignment_expression"),
                              "cpp": _s("assignment_expression")},
    "call_expression": {"python": _s("call"), "javascript": _s("call_expression", "new_expression"),
                        "cpp": _s("call_expression")},
    "member_expression": {"python": _s("attribute"), "javascript": _s("member_expression"),
                          "cpp": _s("field_expression", "qualified_identifier")},
    "subscript_expression": {"python": _s("subscript"), "javascript": _s("subscript_expression"),
                             "cpp": _s("subscript_expression")},
    "binary_expression": {"python": _s("binary_operator", "boolean_operator", "comparison_operator"),
                          "javascript": _s("binary_expression"), "cpp": _s("binary_expression")},
    "unary_expression": {"python": _s("unary_operator", "not_operator"),
                         "javascript": _s("unary_expression", "update_expression"),
                         "cpp": _s("unary_expression", "update_expression", "pointer_expression")},
    "conditional_expression": {"python": _s("conditional_expression"), "javascript": _s("ternary_expression"),
                               "cpp": _s("conditional_expression")},
    "string_literal": {"python": _s("string", "concatenated_string"),
                       "javascript": _s("string", "template_string"),
                       "cpp": _s("string_literal", "raw_string_literal", "char_literal", "concatenated_string")},
    "numeric_literal": {"python": _s("integer", "float"), "javascript": _s("number"),
                        "cpp": _s("number_literal")},
    "boolean_literal": {"python": _s("true", "false"), "javascript": _s("true", "false"),
                        "cpp": _s("true", "false")},
    "null_literal": {"python": _s("none"), "javascript": _s("null", "undefined"), "cpp": _s("null")},
    "array_literal": {"python": _s("list", "tuple", "set"), "javascript": _s("array"),
                      "cpp": _s("initializer_list")},
    "object_literal": {"python": _s("dictionary"), "javascript": _s("object"), "cpp": _s()},
    "annotation": {"python": _s("decorator"), "javascript": _s("decorator"), "cpp": _s("attribute_declaration")},
    "decorator": {"python": _s("decorator"), "javascript": _s("decorator"), "cpp": _s()},
    "attribute": {"python": _s(), "javascript": _s(), "cpp": _s("attribute", "attribute_declaration")},
    "access_modifier": {"python": _s(), "javascript": _s(), "cpp": _s("access_specifier")},
    "identifier": {"python": _s("identifier"),
                   "javascript": _s("identifier", "property_identifier", "shorthand_property_identifier",
                                    "shorthand_property_identifier_pattern", "private_property_identifier"),
                   "cpp": _s("identifier", "field_identifier", "type_identifier", "namespace_identifier")},
    "comment": {"python": _s("comment"), "javascript": _s("comment", "html_comment"), "cpp": _s("comment")},
}

_COMPOSITE = {
    "literal": ["string_literal", "numeric_literal", "boolean_literal", "null_literal",
                "array_literal", "object_literal"],
    "definition": ["function_declaration", "method_declaration", "class_declaration",
                   "struct_declaration", "enum_declaration", "namespace"],
}
from selector_new import (NEW_TYPES, NEW_DECLARATIONS, NEW_EXPRESSIONS, NEW_STATEMENT_TYPES,
                          PARAM_PARENTS as _NEW_PARAM_PARENTS, ARG_PARENTS as _NEW_ARG_PARENTS,
                          OPERATOR_PARENTS as _NEW_OPERATOR_PARENTS)

NEW_LANGS = ("rust", "java", "go", "haskell")
ALL_LANGS = ("python", "javascript", "cpp") + NEW_LANGS
for _name, _per_lang in NEW_TYPES.items():
    TYPES.setdefault(_name, {}).update(_per_lang)
for _name, _parts in _COMPOSITE.items():
    TYPES[_name] = {lang: set().union(*(TYPES[p].get(lang, set()) for p in _parts))
                    for lang in ALL_LANGS}
TYPES["definition"]["python"] |= {"decorated_definition"}
TYPES["definition"]["cpp"] |= {"template_declaration", "concept_definition"}

TYPES["declaration"] = {
    "python": TYPES["function_declaration"]["python"] | TYPES["class_declaration"]["python"]
    | {"decorated_definition", "type_alias_statement", "global_statement", "nonlocal_statement"},
    "javascript": TYPES["variable_declaration"]["javascript"] | TYPES["function_declaration"]["javascript"]
    | {"class_declaration", "method_definition", "field_definition"},
    "cpp": _s("declaration", "field_declaration", "function_definition", "type_definition",
              "alias_declaration", "template_declaration", "using_declaration",
              "namespace_definition", "static_assert_declaration", "friend_declaration"),
}
TYPES["declaration"].update(NEW_DECLARATIONS)
TYPES["definition"]["haskell"] |= {"bind", "signature", "type_synomym"}

_EXPRESSIONS = {
    "python": _s("call", "attribute", "subscript", "binary_operator", "boolean_operator",
                 "comparison_operator", "unary_operator", "not_operator", "conditional_expression",
                 "lambda", "await", "named_expression", "list_comprehension", "dictionary_comprehension",
                 "set_comprehension", "generator_expression", "parenthesized_expression", "string",
                 "concatenated_string", "integer", "float", "true", "false", "none", "list", "tuple",
                 "set", "dictionary", "identifier", "yield"),
    "javascript": _s("call_expression", "new_expression", "member_expression", "subscript_expression",
                     "binary_expression", "unary_expression", "update_expression", "ternary_expression",
                     "assignment_expression", "augmented_assignment_expression", "arrow_function",
                     "function_expression", "await_expression", "yield_expression",
                     "parenthesized_expression", "sequence_expression", "string", "template_string",
                     "number", "true", "false", "null", "undefined", "array", "object", "identifier",
                     "this", "regex", "class"),
    "cpp": _s("call_expression", "field_expression", "subscript_expression", "binary_expression",
              "unary_expression", "update_expression", "pointer_expression", "conditional_expression",
              "assignment_expression", "cast_expression", "sizeof_expression", "lambda_expression",
              "new_expression", "delete_expression", "parenthesized_expression", "comma_expression",
              "string_literal", "raw_string_literal", "char_literal", "concatenated_string",
              "number_literal", "true", "false", "null", "this", "identifier", "qualified_identifier"),
}
_EXPRESSIONS.update(NEW_EXPRESSIONS)

_PARAM_PARENTS = {"parameters", "lambda_parameters", "formal_parameters", "parameter_list"} | _NEW_PARAM_PARENTS
_ARG_PARENTS = {"argument_list", "arguments"} | _NEW_ARG_PARENTS
_OPERATOR_PARENTS = {
    "binary_operator", "boolean_operator", "comparison_operator", "unary_operator", "not_operator",
    "augmented_assignment", "assignment", "binary_expression", "unary_expression", "update_expression",
    "assignment_expression", "augmented_assignment_expression", "pointer_expression",
} | _NEW_OPERATOR_PARENTS


def _is_statement(node, lang):
    t = node.type
    if lang in NEW_LANGS:
        if lang == "haskell":
            return t in NEW_STATEMENT_TYPES[lang] and node.parent is not None \
                and node.parent.type in ("declarations", "local_binds", "class_declarations",
                                         "instance_declarations")
        if t.endswith("_statement") or t in NEW_STATEMENT_TYPES[lang]:
            return True
        if lang == "rust":
            return t.endswith("_item") and node.parent is not None and node.parent.type == "block"
        return False
    if t.endswith("_statement") or t == "statement":
        return True
    if lang == "python":
        return t in ("function_definition", "class_definition", "decorated_definition")
    if lang == "javascript":
        return t in ("function_declaration", "generator_function_declaration", "class_declaration",
                     "lexical_declaration", "variable_declaration")
    return t in ("declaration", "function_definition", "for_range_loop") and node.parent is not None \
        and node.parent.type in ("compound_statement", "translation_unit", "declaration_list",
                                 "case_statement")


def _is_constant_decl(node, lang):
    if lang == "javascript":
        return node.type == "lexical_declaration" and node.child_count > 0 and node.children[0].type == "const"
    if lang == "cpp":
        if node.type not in ("declaration", "field_declaration"):
            return False
        return any(c.type == "type_qualifier" and c.text in (b"const", b"constexpr", b"constinit")
                   for c in node.children)
    return False


def matches(selector, node, lang):
    t = node.type
    if selector in TYPES:
        if t in TYPES[selector].get(lang, ()):
            return True
    if lang in NEW_LANGS and selector in ("variable_declaration", "constant_declaration",
                                          "method_declaration"):
        if selector == "method_declaration" and lang == "rust":
            return t == "function_item" and node.parent is not None \
                and node.parent.type == "declaration_list" and node.parent.parent is not None \
                and node.parent.parent.type in ("impl_item", "trait_item")
        if selector == "constant_declaration" and lang == "java":
            return t in ("field_declaration", "local_variable_declaration") and any(
                c.type == "modifiers" and b"final" in c.text.split() for c in node.children)
        return False
    if selector == "variable_declaration":
        if lang == "python":
            return t == "expression_statement" and node.named_child_count == 1 \
                and node.named_children[0].type == "assignment"
        if lang == "cpp":
            return t == "declaration" and not any(
                c.type == "function_declarator" for c in node.named_children)
        return False
    if selector == "constant_declaration":
        return _is_constant_decl(node, lang)
    if selector == "method_declaration":
        if lang == "python":
            return t == "function_definition" and node.parent is not None \
                and node.parent.type == "block" and node.parent.parent is not None \
                and node.parent.parent.type == "class_definition"
        if lang == "cpp":
            return t == "function_definition" and node.parent is not None \
                and node.parent.type == "field_declaration_list"
        return False
    if selector == "statement":
        return _is_statement(node, lang)
    if selector == "expression":
        return t in _EXPRESSIONS[lang]
    if selector in ("parameter", "argument"):
        parents = _PARAM_PARENTS if selector == "parameter" else _ARG_PARENTS
        p = node.parent
        return (node.is_named and not node.is_extra and p is not None and p.type in parents)
    if selector == "operator":
        p = node.parent
        if p is None or node.is_named or p.type not in _OPERATOR_PARENTS:
            return False
        return node.type not in ("(", ")", ",")
    return False


def find_nodes(selector, root, lang):
    """Return list of (start_byte, end_byte) for matching nodes, deduplicated."""
    seen = set()
    out = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.end_byte > node.start_byte and matches(selector, node, lang):
            key = (node.start_byte, node.end_byte)
            if key not in seen:
                seen.add(key)
                out.append(key)
        stack.extend(node.children)
    return out
