"""Generic AST node-type selectors mapped onto tree-sitter grammars."""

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

import selectors_new as _new

ROOTS = {"python": "module", "javascript": "program", "cpp": "translation_unit"}

# Simple type-name mappings: selector -> lang -> set of node types
T = {
    "namespace": {"cpp": {"namespace_definition"}},
    "import": {"python": {"import_statement", "import_from_statement", "future_import_statement"},
               "javascript": {"import_statement"},
               "cpp": {"preproc_include", "using_declaration"}},
    "export": {"javascript": {"export_statement"}},
    "type_declaration": {"python": {"type_alias_statement"},
                         "cpp": {"type_definition", "alias_declaration"}},
    "class_declaration": {"python": {"class_definition"},
                          "javascript": {"class_declaration", "class"}},
    "type": {"python": {"type"},
             "cpp": {"primitive_type", "type_identifier", "sized_type_specifier",
                     "template_type", "type_descriptor", "placeholder_type_specifier"}},
    "generic_type": {"python": {"generic_type"}, "cpp": {"template_type"}},
    "block": {"python": {"block"}, "javascript": {"statement_block"},
              "cpp": {"compound_statement"}},
    "return_statement": {"python": {"return_statement"}, "javascript": {"return_statement"},
                         "cpp": {"return_statement", "co_return_statement"}},
    "throw_statement": {"python": {"raise_statement"}, "javascript": {"throw_statement"},
                        "cpp": {"throw_statement"}},
    "break_statement": {l: {"break_statement"} for l in ROOTS},
    "continue_statement": {l: {"continue_statement"} for l in ROOTS},
    "if_statement": {l: {"if_statement"} for l in ROOTS},
    "else_clause": {l: {"else_clause"} for l in ROOTS},
    "switch_statement": {"python": {"match_statement"}, "javascript": {"switch_statement"},
                         "cpp": {"switch_statement"}},
    "case_clause": {"python": {"case_clause"}, "javascript": {"switch_case", "switch_default"},
                    "cpp": {"case_statement"}},
    "for_statement": {"python": {"for_statement"},
                      "javascript": {"for_statement", "for_in_statement"},
                      "cpp": {"for_statement", "for_range_loop"}},
    "while_statement": {l: {"while_statement"} for l in ROOTS},
    "do_while_statement": {"javascript": {"do_statement"}, "cpp": {"do_statement"}},
    "try_statement": {"python": {"try_statement"}, "javascript": {"try_statement"},
                      "cpp": {"try_statement", "seh_try_statement"}},
    "catch_clause": {"python": {"except_clause", "except_group_clause"},
                     "javascript": {"catch_clause"},
                     "cpp": {"catch_clause", "seh_except_clause"}},
    "finally_clause": {"python": {"finally_clause"}, "javascript": {"finally_clause"},
                       "cpp": {"seh_finally_clause"}},
    "assignment_expression": {"python": {"assignment", "augmented_assignment", "named_expression"},
                              "javascript": {"assignment_expression",
                                             "augmented_assignment_expression"},
                              "cpp": {"assignment_expression"}},
    "call_expression": {"python": {"call"}, "javascript": {"call_expression"},
                        "cpp": {"call_expression"}},
    "member_expression": {"python": {"attribute"}, "javascript": {"member_expression"},
                          "cpp": {"field_expression"}},
    "subscript_expression": {"python": {"subscript"}, "javascript": {"subscript_expression"},
                             "cpp": {"subscript_expression"}},
    "binary_expression": {"python": {"binary_operator", "boolean_operator", "comparison_operator"},
                          "javascript": {"binary_expression"}, "cpp": {"binary_expression"}},
    "unary_expression": {"python": {"unary_operator", "not_operator"},
                         "javascript": {"unary_expression", "update_expression"},
                         "cpp": {"unary_expression", "update_expression", "pointer_expression"}},
    "conditional_expression": {"python": {"conditional_expression"},
                               "javascript": {"ternary_expression"},
                               "cpp": {"conditional_expression"}},
    "string_literal": {"python": {"string", "concatenated_string"},
                       "javascript": {"string", "template_string"},
                       "cpp": {"string_literal", "raw_string_literal", "char_literal",
                               "concatenated_string"}},
    "numeric_literal": {"python": {"integer", "float"}, "javascript": {"number"},
                        "cpp": {"number_literal"}},
    "boolean_literal": {l: {"true", "false"} for l in ROOTS},
    "null_literal": {"python": {"none"}, "javascript": {"null", "undefined"},
                     "cpp": {"null"}},
    "array_literal": {"python": {"list"}, "javascript": {"array"},
                      "cpp": {"initializer_list"}},
    "object_literal": {"python": {"dictionary"}, "javascript": {"object"}},
    "decorator": {"python": {"decorator"}, "javascript": {"decorator"}},
    "attribute": {"cpp": {"attribute_declaration", "attribute_specifier"}},
    "access_modifier": {"cpp": {"access_specifier"}},
    "comment": {l: {"comment"} for l in ROOTS},
    "identifier": {"python": {"identifier"},
                   "javascript": {"identifier", "property_identifier",
                                  "shorthand_property_identifier",
                                  "private_property_identifier"},
                   "cpp": {"identifier", "field_identifier", "namespace_identifier"}},
}
T["literal"] = {l: set().union(*(T[k].get(l, set()) for k in (
    "string_literal", "numeric_literal", "boolean_literal", "null_literal",
    "array_literal", "object_literal"))) for l in ROOTS}
T["literal"]["javascript"] |= {"regex"}

EXPR_EXTRA = {
    "python": {"call", "attribute", "subscript", "binary_operator", "boolean_operator",
               "comparison_operator", "unary_operator", "not_operator", "lambda",
               "assignment", "augmented_assignment", "named_expression", "await",
               "list_comprehension", "dictionary_comprehension", "set_comprehension",
               "generator_expression", "conditional_expression", "parenthesized_expression"},
    "javascript": {"arrow_function", "function_expression", "class", "generator_function"},
    "cpp": {"lambda_expression"},
}

OPERATOR_PARENTS = {
    "python": {"binary_operator", "boolean_operator", "comparison_operator", "unary_operator",
               "not_operator", "augmented_assignment", "assignment", "named_expression"},
    "javascript": {"binary_expression", "unary_expression", "update_expression",
                   "assignment_expression", "augmented_assignment_expression",
                   "ternary_expression"},
    "cpp": {"binary_expression", "unary_expression", "update_expression",
            "assignment_expression", "pointer_expression", "conditional_expression"},
}
_PUNCT_NOT_OPS = {"(", ")", "[", "]", "{", "}", ",", ";", ":"}


def _is_class_body_function(node, lang):
    p = node.parent
    if p is not None and p.type == "decorated_definition":
        p = p.parent
    if lang == "python":
        return p is not None and p.type == "block" and p.parent is not None \
            and p.parent.type == "class_definition"
    if lang == "cpp":
        if p is not None and p.type == "template_declaration":
            p = p.parent
        return p is not None and p.type == "field_declaration_list"
    return False


def _has_function_declarator(node):
    d = node.child_by_field_name("declarator")
    while d is not None:
        if d.type == "function_declarator":
            return True
        if d.type in ("pointer_declarator", "reference_declarator", "attributed_declarator",
                      "parenthesized_declarator"):
            nxt = d.child_by_field_name("declarator")
            if nxt is None:
                nxt = next((c for c in d.named_children if "declarator" in c.type), None)
            d = nxt
            continue
        return False
    return False


def _first_tokens(node):
    return [c.type for c in node.children]


def _is_const_decl(node, lang):
    if lang == "javascript":
        return node.type == "lexical_declaration" and node.child_count > 0 \
            and node.children[0].type == "const"
    if lang == "cpp":
        if node.type != "declaration" or _has_function_declarator(node):
            return False
        for c in node.children:
            if c.type == "type_qualifier" and c.text in (b"const", b"constexpr", b"constinit"):
                return True
        return False
    return False


def node_matches(sel, node, lang):
    if lang in _new.NEW_LANGS:
        return _new.node_matches(sel, node, lang)
    t = node.type
    if sel in ("program", "module"):
        return node.parent is None and t == ROOTS[lang]
    if sel in T:
        types = T[sel].get(lang)
        if not types or t not in types or not node.is_named:
            return False
        if sel == "type" and lang == "cpp" and node.parent is not None and \
                node.parent.type in ("struct_specifier", "class_specifier", "union_specifier",
                                     "enum_specifier", "type_definition", "alias_declaration") \
                and node.parent.child_by_field_name("body") is not None \
                and node.parent.child_by_field_name("name") == node:
            return False
        return True
    if sel == "statement":
        if t.endswith("_statement") and t not in ("case_statement",):
            return True
        if lang == "python":
            return t in ("function_definition", "class_definition", "decorated_definition")
        if lang == "javascript":
            return t in ("lexical_declaration", "variable_declaration", "function_declaration",
                         "class_declaration", "generator_function_declaration")
        if lang == "cpp":
            return t in ("for_range_loop", "declaration") and \
                (node.parent is not None and node.parent.type == "compound_statement")
        return False
    if sel == "expression":
        if node.is_named and t.endswith("_expression") and t != "parenthesized_expression":
            return True
        return t in EXPR_EXTRA.get(lang, set())
    if sel == "function_declaration":
        if lang == "python":
            return t == "function_definition"
        if lang == "javascript":
            return t in ("function_declaration", "generator_function_declaration")
        if lang == "cpp":
            if t == "function_definition":
                return True
            return t == "declaration" and _has_function_declarator(node)
        return False
    if sel == "method_declaration":
        if lang == "python":
            return t == "function_definition" and _is_class_body_function(node, lang)
        if lang == "javascript":
            return t == "method_definition"
        if lang == "cpp":
            if t == "function_definition":
                if _is_class_body_function(node, lang):
                    return True
                d = node.child_by_field_name("declarator")
                if d is not None and d.type == "function_declarator":
                    n = d.child_by_field_name("declarator")
                    return n is not None and n.type == "qualified_identifier"
                return False
            return t == "field_declaration" and _has_function_declarator(node)
        return False
    if sel == "class_declaration":  # cpp
        return lang == "cpp" and t == "class_specifier" \
            and node.child_by_field_name("body") is not None
    if sel == "struct_declaration":
        return lang == "cpp" and t in ("struct_specifier", "union_specifier") \
            and node.child_by_field_name("body") is not None
    if sel == "enum_declaration":
        return lang == "cpp" and t == "enum_specifier" \
            and node.child_by_field_name("body") is not None
    if sel == "interface_declaration":
        return False
    if sel == "field_declaration":
        if lang == "javascript":
            return t == "field_definition"
        if lang == "cpp":
            return t == "field_declaration" and not _has_function_declarator(node)
        return False
    if sel == "declaration":
        if lang == "python":
            return t in ("function_definition", "class_definition", "type_alias_statement")
        if lang == "javascript":
            return t in ("lexical_declaration", "variable_declaration", "function_declaration",
                         "generator_function_declaration", "class_declaration")
        if lang == "cpp":
            return t in ("declaration", "field_declaration", "type_definition",
                         "alias_declaration")
        return False
    if sel == "definition":
        if lang == "python":
            return t in ("function_definition", "class_definition")
        if lang == "javascript":
            return t in ("function_declaration", "generator_function_declaration",
                         "class_declaration", "method_definition", "field_definition")
        if lang == "cpp":
            if t in ("function_definition", "namespace_definition"):
                return True
            return t in ("class_specifier", "struct_specifier", "enum_specifier",
                         "union_specifier") and node.child_by_field_name("body") is not None
        return False
    if sel == "variable_declaration":
        if lang == "python":
            return t == "assignment" and node.parent is not None \
                and node.parent.type == "expression_statement"
        if lang == "javascript":
            return t in ("lexical_declaration", "variable_declaration")
        if lang == "cpp":
            return t == "declaration" and not _has_function_declarator(node)
        return False
    if sel == "constant_declaration":
        return _is_const_decl(node, lang)
    if sel == "parameter":
        p = node.parent
        if not node.is_named or p is None or t in ("comment",):
            return False
        if lang == "python":
            return p.type in ("parameters", "lambda_parameters") and t not in (
                "positional_separator", "keyword_separator")
        if lang == "javascript":
            if p.type == "formal_parameters":
                return True
            return p.type == "arrow_function" and p.child_by_field_name("parameter") == node
        if lang == "cpp":
            return t in ("parameter_declaration", "optional_parameter_declaration",
                         "variadic_parameter_declaration")
        return False
    if sel == "argument":
        p = node.parent
        if not node.is_named or p is None or t == "comment":
            return False
        if lang == "javascript":
            return p.type == "arguments"
        return p.type == "argument_list"
    if sel == "annotation":
        if lang == "python":
            p = node.parent
            return t == "type" and p is not None and p.type in (
                "typed_parameter", "typed_default_parameter", "function_definition",
                "assignment")
        return False
    if sel == "operator":
        if lang == "cpp" and t == "operator_name":
            return True
        p = node.parent
        if node.is_named or p is None or p.type not in OPERATOR_PARENTS[lang]:
            return False
        if t in _PUNCT_NOT_OPS:
            return False
        # skip anonymous keyword-like tokens that are part of non-operator syntax
        return True
    return False


def find_selector_matches(selector, tree, lang):
    """Yield (start_byte, end_byte) for each matching node."""
    seen = set()
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.end_byte > node.start_byte and node_matches(selector, node, lang):
            key = _new.node_span(selector, node, lang)
            if key not in seen:
                seen.add(key)
                yield key
        stack.extend(reversed(node.children))
