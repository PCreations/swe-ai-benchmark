"""Generic AST node-type selectors mapped onto tree-sitter grammars."""
from pattern_match import get_parser

SELECTOR_TYPES = [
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
SELECTOR_SET = set(SELECTOR_TYPES)

# Simple type-name mappings: selector -> language -> set of tree-sitter node types.
_S = {
    "program": {"python": {"module"}, "javascript": {"program"}, "cpp": {"translation_unit"}},
    "module": {"python": {"module"}, "javascript": {"program"}, "cpp": {"translation_unit"}},
    "namespace": {"cpp": {"namespace_definition"}},
    "import": {
        "python": {"import_statement", "import_from_statement", "future_import_statement"},
        "javascript": {"import_statement"},
        "cpp": {"preproc_include"},
    },
    "export": {"javascript": {"export_statement"}},
    "type_declaration": {
        "python": {"type_alias_statement"},
        "cpp": {"type_definition", "alias_declaration"},
    },
    "function_declaration": {
        "python": {"function_definition"},
        "javascript": {"function_declaration", "generator_function_declaration"},
        "cpp": {"function_definition"},
    },
    "class_declaration": {
        "python": {"class_definition"},
        "javascript": {"class_declaration"},
        "cpp": {"class_specifier"},
    },
    "struct_declaration": {"cpp": {"struct_specifier", "union_specifier"}},
    "enum_declaration": {"cpp": {"enum_specifier"}},
    "field_declaration": {"javascript": {"field_definition"}, "cpp": {"field_declaration"}},
    "generic_type": {"python": {"generic_type"}, "cpp": {"template_type"}},
    "block": {"python": {"block"}, "javascript": {"statement_block"}, "cpp": {"compound_statement"}},
    "return_statement": {
        "python": {"return_statement"}, "javascript": {"return_statement"},
        "cpp": {"return_statement", "co_return_statement"},
    },
    "throw_statement": {
        "python": {"raise_statement"}, "javascript": {"throw_statement"},
        "cpp": {"throw_statement"},
    },
    "break_statement": {l: {"break_statement"} for l in ("python", "javascript", "cpp")},
    "continue_statement": {l: {"continue_statement"} for l in ("python", "javascript", "cpp")},
    "if_statement": {l: {"if_statement"} for l in ("python", "javascript", "cpp")},
    "else_clause": {l: {"else_clause"} for l in ("python", "javascript", "cpp")},
    "switch_statement": {
        "python": {"match_statement"}, "javascript": {"switch_statement"},
        "cpp": {"switch_statement"},
    },
    "case_clause": {
        "python": {"case_clause"}, "javascript": {"switch_case", "switch_default"},
        "cpp": {"case_statement"},
    },
    "for_statement": {
        "python": {"for_statement"}, "javascript": {"for_statement", "for_in_statement"},
        "cpp": {"for_statement", "for_range_loop"},
    },
    "while_statement": {l: {"while_statement"} for l in ("python", "javascript", "cpp")},
    "do_while_statement": {"javascript": {"do_statement"}, "cpp": {"do_statement"}},
    "try_statement": {
        "python": {"try_statement"}, "javascript": {"try_statement"},
        "cpp": {"try_statement", "seh_try_statement"},
    },
    "catch_clause": {
        "python": {"except_clause", "except_group_clause"},
        "javascript": {"catch_clause"}, "cpp": {"catch_clause", "seh_except_clause"},
    },
    "finally_clause": {
        "python": {"finally_clause"}, "javascript": {"finally_clause"},
        "cpp": {"seh_finally_clause"},
    },
    "assignment_expression": {
        "python": {"assignment", "augmented_assignment", "named_expression"},
        "javascript": {"assignment_expression", "augmented_assignment_expression"},
        "cpp": {"assignment_expression"},
    },
    "call_expression": {"python": {"call"}, "javascript": {"call_expression"},
                        "cpp": {"call_expression"}},
    "member_expression": {"python": {"attribute"}, "javascript": {"member_expression"},
                          "cpp": {"field_expression"}},
    "subscript_expression": {"python": {"subscript"}, "javascript": {"subscript_expression"},
                             "cpp": {"subscript_expression"}},
    "binary_expression": {
        "python": {"binary_operator", "boolean_operator", "comparison_operator"},
        "javascript": {"binary_expression"}, "cpp": {"binary_expression"},
    },
    "unary_expression": {
        "python": {"unary_operator", "not_operator"},
        "javascript": {"unary_expression", "update_expression"},
        "cpp": {"unary_expression", "update_expression", "pointer_expression"},
    },
    "conditional_expression": {
        "python": {"conditional_expression"}, "javascript": {"ternary_expression"},
        "cpp": {"conditional_expression"},
    },
    "string_literal": {
        "python": {"string"}, "javascript": {"string", "template_string"},
        "cpp": {"string_literal", "raw_string_literal", "char_literal"},
    },
    "numeric_literal": {"python": {"integer", "float"}, "javascript": {"number"},
                        "cpp": {"number_literal"}},
    "boolean_literal": {l: {"true", "false"} for l in ("python", "javascript", "cpp")},
    "null_literal": {"python": {"none"}, "javascript": {"null"}, "cpp": {"null"}},
    "array_literal": {"python": {"list"}, "javascript": {"array"}},
    "object_literal": {"python": {"dictionary"}, "javascript": {"object"}},
    "decorator": {"python": {"decorator"}, "javascript": {"decorator"}},
    "attribute": {"cpp": {"attribute_declaration"}},
    "access_modifier": {"cpp": {"access_specifier"}},
    "identifier": {
        "python": {"identifier"},
        "javascript": {"identifier", "property_identifier", "shorthand_property_identifier",
                       "shorthand_property_identifier_pattern", "private_property_identifier"},
        "cpp": {"identifier", "field_identifier", "type_identifier", "namespace_identifier"},
    },
    "comment": {l: {"comment"} for l in ("python", "javascript", "cpp")},
}

_EXPR = {
    "python": {
        "await", "binary_operator", "boolean_operator", "call", "comparison_operator",
        "conditional_expression", "lambda", "named_expression", "not_operator",
        "unary_operator", "attribute", "subscript", "parenthesized_expression",
        "list_comprehension", "dictionary_comprehension", "set_comprehension",
        "generator_expression", "string", "concatenated_string", "integer", "float",
        "true", "false", "none", "list", "dictionary", "set", "tuple", "ellipsis",
    },
    "javascript": {
        "assignment_expression", "augmented_assignment_expression", "await_expression",
        "binary_expression", "call_expression", "member_expression", "subscript_expression",
        "new_expression", "parenthesized_expression", "sequence_expression",
        "ternary_expression", "unary_expression", "update_expression", "yield_expression",
        "arrow_function", "function_expression", "generator_function", "class",
        "string", "template_string", "number", "regex", "true", "false", "null",
        "undefined", "array", "object", "this", "super",
    },
    "cpp": {
        "assignment_expression", "binary_expression", "call_expression", "cast_expression",
        "comma_expression", "conditional_expression", "field_expression",
        "subscript_expression", "unary_expression", "update_expression",
        "pointer_expression", "parenthesized_expression", "sizeof_expression",
        "alignof_expression", "new_expression", "delete_expression", "lambda_expression",
        "co_await_expression", "fold_expression", "compound_literal_expression",
        "string_literal", "raw_string_literal", "concatenated_string", "char_literal",
        "number_literal", "true", "false", "null", "this", "user_defined_literal",
        "initializer_list",
    },
}

_LITERAL_PARTS = ("string_literal", "numeric_literal", "boolean_literal", "null_literal",
                  "array_literal", "object_literal")
_LITERAL_EXTRA = {"python": {"concatenated_string"}, "javascript": {"regex"},
                  "cpp": {"concatenated_string", "user_defined_literal"}}


def _simple(sel, lang):
    return _S.get(sel, {}).get(lang, set())


def _parent_types(stack):
    return [n.type for n, _ in stack]


def _is_py_method(node):
    p = node.parent
    if p is not None and p.type == "decorated_definition":
        p = p.parent
    if p is None or p.type != "block":
        return False
    gp = p.parent
    return gp is not None and gp.type == "class_definition"


def _cpp_decl_is_function(node):
    d = node.child_by_field_name("declarator")
    while d is not None and d.type in ("pointer_declarator", "reference_declarator",
                                       "attributed_declarator", "parenthesized_declarator"):
        nd = d.child_by_field_name("declarator")
        if nd is None:
            break
        d = nd
    return d is not None and d.type == "function_declarator"


def _cpp_is_const(node):
    for c in node.children:
        if c.type == "type_qualifier" and c.text.strip() in (b"const", b"constexpr", b"constinit"):
            return True
        if c.type in ("const", "constexpr"):
            return True
    return False


def _matches(sel, lang, node, field):
    t = node.type
    named = node.is_named
    if sel == "operator":
        return field in ("operator", "operators")
    if not named:
        return False
    if sel == "expression":
        return t in _EXPR[lang]
    if sel == "literal":
        if t in _LITERAL_EXTRA[lang]:
            return True
        return any(t in _simple(p, lang) for p in _LITERAL_PARTS)
    if sel == "statement":
        if lang == "cpp" and t in ("for_range_loop", "declaration") and sel == "statement":
            return t == "for_range_loop" or (node.parent is not None and node.parent.type == "compound_statement")
        if lang == "javascript" and t in ("lexical_declaration", "variable_declaration"):
            return True
        return t.endswith("_statement") and not t.startswith("type_alias") and t not in (
            "compound_statement", "statement_block", "case_statement")
    if sel == "parameter":
        p = node.parent
        return p is not None and t != "comment" and p.type in (
            "parameters", "lambda_parameters", "formal_parameters", "parameter_list")
    if sel == "argument":
        p = node.parent
        return p is not None and t != "comment" and p.type in ("argument_list", "arguments")
    if sel == "variable_declaration":
        return _is_var_decl(lang, node)
    if sel == "constant_declaration":
        if lang == "javascript":
            return t == "lexical_declaration" and node.child(0) is not None and node.child(0).type == "const"
        if lang == "cpp":
            return t == "declaration" and not _cpp_decl_is_function(node) and _cpp_is_const(node)
        return False
    if sel == "method_declaration":
        if lang == "python":
            return t == "function_definition" and _is_py_method(node)
        if lang == "javascript":
            return t == "method_definition"
        if lang == "cpp":
            p = node.parent
            if p is not None and p.type == "template_declaration":
                p = p.parent
            if t == "function_definition":
                return p is not None and p.type == "field_declaration_list"
            if t == "field_declaration":
                return _cpp_decl_is_function(node)
            return False
    if sel == "function_declaration" and lang == "cpp":
        return t == "function_definition" or (t == "declaration" and _cpp_decl_is_function(node))
    if sel == "type":
        if lang == "python":
            return t == "type"
        if lang == "cpp":
            return field == "type" or t == "type_descriptor"
        return False
    if sel == "annotation":
        if lang == "python":
            return t == "type"
        return False
    if sel == "definition":
        if lang == "python":
            return t in ("function_definition", "class_definition", "decorated_definition")
        if lang == "javascript":
            return t in ("function_declaration", "generator_function_declaration",
                         "class_declaration", "method_definition", "field_definition")
        return t in ("function_definition", "namespace_definition", "concept_definition") or (
            t in ("class_specifier", "struct_specifier", "union_specifier", "enum_specifier")
            and node.child_by_field_name("body") is not None)
    if sel == "declaration":
        for sub in ("variable_declaration", "constant_declaration", "type_declaration",
                    "function_declaration", "class_declaration", "struct_declaration",
                    "enum_declaration", "field_declaration", "namespace"):
            if _matches(sub, lang, node, field):
                return True
        if lang == "cpp" and t in ("declaration", "template_declaration"):
            return True
        return False
    return t in _simple(sel, lang)


def _is_var_decl(lang, node):
    t = node.type
    if lang == "javascript":
        return t in ("lexical_declaration", "variable_declaration")
    if lang == "cpp":
        return t == "declaration" and not _cpp_decl_is_function(node)
    if lang == "python":
        return t == "assignment" and node.parent is not None and node.parent.type == "expression_statement"
    return False


def find_selector_matches(selector, lang, src_bytes, tree=None):
    """Return list of (start_byte, end_byte) in pre-order traversal order."""
    if tree is None:
        tree = get_parser(lang).parse(src_bytes)
    out = []
    cursor = tree.walk()
    # Iterative pre-order traversal tracking field names.
    while True:
        node = cursor.node
        if node.end_byte > node.start_byte and _matches(selector, lang, node, cursor.field_name):
            end = node.end_byte
            if node.type.startswith("preproc_"):
                while end > node.start_byte and src_bytes[end - 1:end] in (b"\n", b"\r", b" ", b"\t"):
                    end -= 1
            out.append((node.start_byte, end))
        if cursor.goto_first_child():
            continue
        while not cursor.goto_next_sibling():
            if not cursor.goto_parent():
                return out
