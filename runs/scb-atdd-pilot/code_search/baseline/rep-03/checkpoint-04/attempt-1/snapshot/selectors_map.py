"""Mapping from generic selector node types to tree-sitter node types."""

SELECTOR_NAMES = [
    "program", "module", "namespace", "import", "export", "declaration",
    "definition", "variable_declaration", "constant_declaration",
    "type_declaration", "function_declaration", "method_declaration",
    "class_declaration", "interface_declaration", "struct_declaration",
    "enum_declaration", "field_declaration", "type", "generic_type",
    "parameter", "argument", "block", "statement", "return_statement",
    "throw_statement", "break_statement", "continue_statement",
    "if_statement", "else_clause", "switch_statement", "case_clause",
    "for_statement", "while_statement", "do_while_statement",
    "try_statement", "catch_clause", "finally_clause", "expression",
    "assignment_expression", "call_expression", "member_expression",
    "subscript_expression", "binary_expression", "unary_expression",
    "conditional_expression", "literal", "string_literal", "numeric_literal",
    "boolean_literal", "null_literal", "array_literal", "object_literal",
    "annotation", "decorator", "attribute", "access_modifier", "operator",
    "identifier", "comment",
]
SELECTOR_SET = set(SELECTOR_NAMES)

OPERATOR_TOKENS = {
    "+", "-", "*", "/", "%", "**", "//", "@", "<<", ">>", ">>>", "&", "|",
    "^", "~", "!", "&&", "||", "??", "==", "!=", "===", "!==", "<", ">",
    "<=", ">=", "<>", "=", "+=", "-=", "*=", "/=", "%=", "**=", "//=", "@=",
    "<<=", ">>=", ">>>=", "&=", "|=", "^=", "&&=", "||=", "??=", ":=",
    "++", "--", "<=>", "->*", ".*", "and", "or", "not", "in", "is",
    "instanceof", "typeof", "void", "delete", "not in", "is not",
}
OPERATOR_PARENTS = {
    "binary_expression", "unary_expression", "assignment_expression",
    "augmented_assignment_expression", "update_expression",
    "binary_operator", "boolean_operator", "comparison_operator",
    "unary_operator", "not_operator", "augmented_assignment", "assignment",
    "named_expression", "pointer_expression",
}

_TYPES = {
    "python": {
        "program": {"module"},
        "module": {"module"},
        "import": {"import_statement", "import_from_statement",
                   "future_import_statement"},
        "declaration": {"function_definition", "class_definition"},
        "definition": {"function_definition", "class_definition"},
        "variable_declaration": {"assignment"},
        "type_declaration": {"type_alias_statement"},
        "function_declaration": {"function_definition"},
        "class_declaration": {"class_definition"},
        "type": {"type"},
        "generic_type": {"generic_type"},
        "block": {"block"},
        "return_statement": {"return_statement"},
        "throw_statement": {"raise_statement"},
        "break_statement": {"break_statement"},
        "continue_statement": {"continue_statement"},
        "if_statement": {"if_statement"},
        "else_clause": {"else_clause"},
        "switch_statement": {"match_statement"},
        "case_clause": {"case_clause"},
        "for_statement": {"for_statement"},
        "while_statement": {"while_statement"},
        "try_statement": {"try_statement"},
        "catch_clause": {"except_clause", "except_group_clause"},
        "finally_clause": {"finally_clause"},
        "assignment_expression": {"assignment", "augmented_assignment",
                                  "named_expression"},
        "call_expression": {"call"},
        "member_expression": {"attribute"},
        "subscript_expression": {"subscript"},
        "binary_expression": {"binary_operator", "boolean_operator",
                              "comparison_operator"},
        "unary_expression": {"unary_operator", "not_operator"},
        "conditional_expression": {"conditional_expression"},
        "string_literal": {"string"},
        "numeric_literal": {"integer", "float"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"none"},
        "array_literal": {"list"},
        "object_literal": {"dictionary"},
        "decorator": {"decorator"},
        "annotation": {"decorator"},
        "attribute": {"attribute"},
        "identifier": {"identifier"},
        "comment": {"comment"},
        "statement": {"expression_statement", "return_statement",
                      "raise_statement", "break_statement",
                      "continue_statement", "if_statement", "for_statement",
                      "while_statement", "try_statement", "with_statement",
                      "match_statement", "pass_statement", "assert_statement",
                      "delete_statement", "global_statement",
                      "nonlocal_statement", "import_statement",
                      "import_from_statement", "future_import_statement",
                      "print_statement", "exec_statement",
                      "type_alias_statement", "function_definition",
                      "class_definition", "decorated_definition"},
        "expression": {"lambda", "await", "yield", "parenthesized_expression",
                       "generator_expression", "list_comprehension",
                       "dictionary_comprehension", "set_comprehension"},
    },
    "javascript": {
        "program": {"program"},
        "module": {"program"},
        "import": {"import_statement"},
        "export": {"export_statement"},
        "declaration": {"function_declaration", "generator_function_declaration",
                        "class_declaration", "lexical_declaration",
                        "variable_declaration"},
        "definition": {"function_declaration", "generator_function_declaration",
                       "class_declaration", "method_definition",
                       "field_definition"},
        "variable_declaration": {"variable_declaration", "lexical_declaration"},
        "function_declaration": {"function_declaration",
                                 "generator_function_declaration"},
        "method_declaration": {"method_definition"},
        "class_declaration": {"class_declaration"},
        "field_declaration": {"field_definition"},
        "block": {"statement_block"},
        "return_statement": {"return_statement"},
        "throw_statement": {"throw_statement"},
        "break_statement": {"break_statement"},
        "continue_statement": {"continue_statement"},
        "if_statement": {"if_statement"},
        "else_clause": {"else_clause"},
        "switch_statement": {"switch_statement"},
        "case_clause": {"switch_case", "switch_default"},
        "for_statement": {"for_statement", "for_in_statement"},
        "while_statement": {"while_statement"},
        "do_while_statement": {"do_statement"},
        "try_statement": {"try_statement"},
        "catch_clause": {"catch_clause"},
        "finally_clause": {"finally_clause"},
        "assignment_expression": {"assignment_expression",
                                  "augmented_assignment_expression"},
        "call_expression": {"call_expression", "new_expression"},
        "member_expression": {"member_expression"},
        "subscript_expression": {"subscript_expression"},
        "binary_expression": {"binary_expression"},
        "unary_expression": {"unary_expression", "update_expression"},
        "conditional_expression": {"ternary_expression"},
        "string_literal": {"string", "template_string"},
        "numeric_literal": {"number"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"null", "undefined"},
        "array_literal": {"array"},
        "object_literal": {"object"},
        "decorator": {"decorator"},
        "annotation": {"decorator"},
        "identifier": {"identifier"},
        "comment": {"comment", "html_comment"},
        "statement": {"expression_statement", "return_statement",
                      "throw_statement", "break_statement",
                      "continue_statement", "if_statement",
                      "switch_statement", "for_statement", "for_in_statement",
                      "while_statement", "do_statement", "try_statement",
                      "with_statement", "labeled_statement", "empty_statement",
                      "debugger_statement", "statement_block",
                      "import_statement", "export_statement",
                      "lexical_declaration", "variable_declaration",
                      "function_declaration", "generator_function_declaration",
                      "class_declaration"},
        "expression": {"arrow_function", "function_expression",
                       "generator_function", "class", "await_expression",
                       "yield_expression", "parenthesized_expression",
                       "sequence_expression", "spread_element"},
    },
    "cpp": {
        "program": {"translation_unit"},
        "module": {"translation_unit"},
        "namespace": {"namespace_definition"},
        "import": {"preproc_include", "using_declaration"},
        "declaration": {"declaration", "field_declaration",
                        "template_declaration", "alias_declaration",
                        "type_definition", "static_assert_declaration",
                        "friend_declaration"},
        "definition": {"function_definition", "namespace_definition",
                       "concept_definition"},
        "variable_declaration": set(),  # computed by predicate
        "constant_declaration": set(),  # computed by predicate
        "type_declaration": {"type_definition", "alias_declaration"},
        "function_declaration": {"function_definition"},
        "method_declaration": set(),  # computed by predicate
        "class_declaration": {"class_specifier"},
        "struct_declaration": {"struct_specifier"},
        "enum_declaration": {"enum_specifier"},
        "field_declaration": {"field_declaration"},
        "type": {"primitive_type", "type_identifier", "sized_type_specifier",
                 "template_type", "qualified_identifier_type"},
        "generic_type": {"template_type"},
        "block": {"compound_statement"},
        "return_statement": {"return_statement", "co_return_statement"},
        "throw_statement": {"throw_statement"},
        "break_statement": {"break_statement"},
        "continue_statement": {"continue_statement"},
        "if_statement": {"if_statement"},
        "else_clause": {"else_clause"},
        "switch_statement": {"switch_statement"},
        "case_clause": {"case_statement"},
        "for_statement": {"for_statement", "for_range_loop"},
        "while_statement": {"while_statement"},
        "do_while_statement": {"do_statement"},
        "try_statement": {"try_statement"},
        "catch_clause": {"catch_clause"},
        "assignment_expression": {"assignment_expression"},
        "call_expression": {"call_expression"},
        "member_expression": {"field_expression"},
        "subscript_expression": {"subscript_expression"},
        "binary_expression": {"binary_expression"},
        "unary_expression": {"unary_expression", "update_expression",
                             "pointer_expression"},
        "conditional_expression": {"conditional_expression"},
        "string_literal": {"string_literal", "raw_string_literal",
                           "concatenated_string"},
        "numeric_literal": {"number_literal"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"null"},
        "array_literal": set(),
        "object_literal": {"initializer_list"},
        "annotation": {"attribute_declaration"},
        "attribute": {"attribute", "attribute_declaration"},
        "access_modifier": {"access_specifier"},
        "identifier": {"identifier"},
        "comment": {"comment"},
        "statement": {"expression_statement", "return_statement",
                      "co_return_statement", "co_yield_statement",
                      "throw_statement", "break_statement",
                      "continue_statement", "goto_statement", "if_statement",
                      "switch_statement", "case_statement", "for_statement",
                      "for_range_loop", "while_statement", "do_statement",
                      "try_statement", "labeled_statement",
                      "compound_statement", "attributed_statement",
                      "seh_try_statement", "seh_leave_statement"},
        "expression": {"cast_expression", "sizeof_expression",
                       "alignof_expression", "new_expression",
                       "delete_expression", "lambda_expression",
                       "parenthesized_expression", "comma_expression",
                       "co_await_expression", "fold_expression",
                       "compound_literal_expression", "requires_expression"},
    },
}

_EXPR_PARTS = ["assignment_expression", "call_expression", "member_expression",
               "subscript_expression", "binary_expression", "unary_expression",
               "conditional_expression"]
_LIT_PARTS = ["string_literal", "numeric_literal", "boolean_literal",
              "null_literal", "array_literal", "object_literal"]

for _lang, _m in _TYPES.items():
    _m["expression"] = set(_m.get("expression", set()))
    for _p in _EXPR_PARTS:
        _m["expression"] |= _m.get(_p, set())
    _m["literal"] = set()
    for _p in _LIT_PARTS:
        _m["literal"] |= _m.get(_p, set())
    if _lang == "cpp":
        _m["literal"] |= {"char_literal", "user_defined_literal"}


def _python_in_class(node):
    p = node.parent
    if p is not None and p.type == "decorated_definition":
        p = p.parent
    if p is None or p.type != "block":
        return False
    pp = p.parent
    return pp is not None and pp.type == "class_definition"


def _cpp_has_function_declarator(node):
    stack = [c for c in node.children]
    while stack:
        c = stack.pop()
        if c.type == "function_declarator":
            return True
        if c.type in ("compound_statement", "initializer_list",
                      "argument_list", "field_declaration_list"):
            continue
        if c.type.endswith("declarator"):
            stack.extend(c.children)
    return False


def _cpp_is_const(node):
    for c in node.children:
        if c.type == "type_qualifier" and c.text in (b"const", b"constexpr"):
            return True
    return False


def _cpp_method(node):
    if node.type not in ("function_definition", "field_declaration",
                         "declaration", "template_declaration"):
        return False
    if node.type == "function_definition":
        p = node.parent
        if p is not None and p.type == "template_declaration":
            p = p.parent
        if p is not None and p.type == "field_declaration_list":
            return True
        # out-of-class definition: declarator name is qualified
        d = node.child_by_field_name("declarator")
        while d is not None and d.type != "function_declarator":
            d = d.child_by_field_name("declarator")
        if d is not None:
            n = d.child_by_field_name("declarator")
            return n is not None and n.type == "qualified_identifier"
        return False
    if node.type == "field_declaration":
        return _cpp_has_function_declarator(node)
    return False


def matches(selector, node, lang):
    t = node.type
    if selector == "operator":
        if node.is_named:
            return False
        p = node.parent
        return (t in OPERATOR_TOKENS and p is not None
                and p.type in OPERATOR_PARENTS)
    if not node.is_named:
        return False
    if selector == "parameter":
        p = node.parent
        if p is None or t == "comment":
            return False
        return p.type in ("parameters", "lambda_parameters",
                          "formal_parameters", "parameter_list",
                          "template_parameter_list") or (
            lang == "javascript" and p.type == "arrow_function"
            and p.child_by_field_name("parameter") == node)
    if selector == "argument":
        p = node.parent
        if p is None or t == "comment":
            return False
        return p.type in ("argument_list", "arguments")
    if lang == "python" and selector == "method_declaration":
        return t == "function_definition" and _python_in_class(node)
    if lang == "javascript" and selector == "constant_declaration":
        return t == "lexical_declaration" and node.children and \
            node.children[0].type == "const"
    if lang == "cpp":
        if selector == "method_declaration":
            return _cpp_method(node)
        if selector == "variable_declaration":
            return t == "declaration" and not _cpp_has_function_declarator(node)
        if selector == "constant_declaration":
            return (t == "declaration" and _cpp_is_const(node)
                    and not _cpp_has_function_declarator(node))
    return t in _TYPES.get(lang, {}).get(selector, ())


def find_nodes(selector, tree, lang):
    out = []
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        if matches(selector, n, lang):
            out.append(n)
        stack.extend(reversed(n.children))
    return out
