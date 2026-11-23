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


def search_selectors(text, lang, rules, make_pos, conv, data):
    """rules: list of (rule_id, selector). Returns list of result dicts."""
    tree = get_parser(lang).parse(data)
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
