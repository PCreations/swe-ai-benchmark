"""Generic node-type selectors mapped onto tree-sitter grammars."""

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

# Simple type-name mappings: selector -> {lang: set(node types)}
_T = {
    "python": {
        "program": {"module"},
        "module": {"module"},
        "import": {"import_statement", "import_from_statement", "future_import_statement"},
        "class_declaration": {"class_definition"},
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
        "assignment_expression": {"assignment", "augmented_assignment", "named_expression"},
        "call_expression": {"call"},
        "member_expression": {"attribute"},
        "subscript_expression": {"subscript"},
        "binary_expression": {"binary_operator", "boolean_operator", "comparison_operator"},
        "unary_expression": {"unary_operator", "not_operator"},
        "conditional_expression": {"conditional_expression"},
        "string_literal": {"string", "concatenated_string"},
        "numeric_literal": {"integer", "float"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"none"},
        "array_literal": {"list"},
        "object_literal": {"dictionary"},
        "annotation": {"type"},
        "decorator": {"decorator"},
        "identifier": {"identifier"},
        "comment": {"comment"},
        "type": {"type"},
    },
    "javascript": {
        "program": {"program"},
        "module": {"program"},
        "import": {"import_statement"},
        "export": {"export_statement"},
        "declaration": {"function_declaration", "generator_function_declaration",
                        "class_declaration", "lexical_declaration", "variable_declaration"},
        "definition": {"function_declaration", "generator_function_declaration",
                       "class_declaration", "method_definition", "field_definition"},
        "variable_declaration": {"lexical_declaration", "variable_declaration"},
        "type_declaration": {"class_declaration"},
        "function_declaration": {"function_declaration", "generator_function_declaration"},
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
        "assignment_expression": {"assignment_expression", "augmented_assignment_expression"},
        "call_expression": {"call_expression"},
        "member_expression": {"member_expression"},
        "subscript_expression": {"subscript_expression"},
        "binary_expression": {"binary_expression"},
        "unary_expression": {"unary_expression", "update_expression"},
        "conditional_expression": {"ternary_expression"},
        "string_literal": {"string", "template_string"},
        "numeric_literal": {"number"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"null"},
        "array_literal": {"array"},
        "object_literal": {"object"},
        "decorator": {"decorator"},
        "identifier": {"identifier", "property_identifier", "shorthand_property_identifier",
                       "private_property_identifier", "shorthand_property_identifier_pattern"},
        "comment": {"comment", "html_comment"},
    },
    "cpp": {
        "program": {"translation_unit"},
        "module": {"translation_unit"},
        "namespace": {"namespace_definition"},
        "import": {"preproc_include"},
        "generic_type": {"template_type"},
        "block": {"compound_statement"},
        "return_statement": {"return_statement"},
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
        "finally_clause": set(),
        "assignment_expression": {"assignment_expression"},
        "call_expression": {"call_expression"},
        "member_expression": {"field_expression"},
        "subscript_expression": {"subscript_expression"},
        "binary_expression": {"binary_expression"},
        "unary_expression": {"unary_expression", "update_expression", "pointer_expression"},
        "conditional_expression": {"conditional_expression"},
        "string_literal": {"string_literal", "raw_string_literal", "concatenated_string",
                           "char_literal"},
        "numeric_literal": {"number_literal"},
        "boolean_literal": {"true", "false"},
        "null_literal": {"null"},
        "array_literal": {"initializer_list"},
        "object_literal": set(),
        "attribute": {"attribute"},
        "access_modifier": {"access_specifier"},
        "identifier": {"identifier", "field_identifier", "type_identifier",
                       "namespace_identifier"},
        "comment": {"comment"},
        "struct_declaration": {"struct_specifier"},
        "enum_declaration": {"enum_specifier"},
    },
}

for _lang, _m in _T.items():
    _m["literal"] = set().union(*(_m.get(k, set()) for k in (
        "string_literal", "numeric_literal", "boolean_literal", "null_literal",
        "array_literal", "object_literal")))
_T["javascript"]["literal"] |= {"regex"}

_EXTRA_EXPR = {
    "python": {"lambda", "await", "parenthesized_expression", "list_comprehension",
               "dictionary_comprehension", "set_comprehension", "generator_expression",
               "set", "tuple", "yield", "list_splat", "dictionary_splat", "ellipsis"},
    "javascript": {"arrow_function", "function_expression", "generator_function", "class",
                   "await_expression", "new_expression", "parenthesized_expression",
                   "sequence_expression", "yield_expression", "this", "super",
                   "spread_element", "undefined", "meta_property"},
    "cpp": {"lambda_expression", "new_expression", "delete_expression", "cast_expression",
            "sizeof_expression", "alignof_expression", "parenthesized_expression",
            "comma_expression", "this", "co_await_expression", "fold_expression",
            "compound_literal_expression", "user_defined_literal", "requires_expression"},
}
for _lang, _m in _T.items():
    _m["expression"] = set().union(*(_m.get(k, set()) for k in (
        "assignment_expression", "call_expression", "member_expression",
        "subscript_expression", "binary_expression", "unary_expression",
        "conditional_expression", "literal"))) | _EXTRA_EXPR[_lang]

_PARAM_LISTS = {"parameters", "lambda_parameters", "formal_parameters", "parameter_list",
                "template_parameter_list"}
_ARG_LISTS = {"argument_list", "arguments"}
_NOT_PARAM = {"positional_separator", "keyword_separator", "comment"}
_OP_PARENTS = {
    "binary_operator", "boolean_operator", "comparison_operator", "unary_operator",
    "not_operator", "augmented_assignment", "assignment", "named_expression",
    "binary_expression", "unary_expression", "update_expression", "assignment_expression",
    "augmented_assignment_expression", "pointer_expression",
}
_NOT_OP = {"(", ")", "[", "]", "{", "}", ",", ";", ":"}


def _parent_type(n):
    p = n.parent
    return p.type if p is not None else None


def _py_in_class(n):
    """True if statement node n sits directly in a class body."""
    p = n.parent
    if p is not None and p.type == "decorated_definition":
        p = p.parent
    return p is not None and p.type == "block" and _parent_type(p) == "class_definition"


def _py_assign_stmt(n):
    return n.type == "assignment" and _parent_type(n) == "expression_statement"


def _py_assign_is_const(n):
    left = n.child_by_field_name("left")
    if left is None or left.type != "identifier":
        return False
    name = left.text.decode("utf-8", "replace")
    return any(c.isalpha() for c in name) and name.upper() == name


def _cpp_decl_is_function(n):
    d = n.child_by_field_name("declarator")
    while d is not None and d.type in ("pointer_declarator", "reference_declarator",
                                       "attributed_declarator", "parenthesized_declarator"):
        if d.type == "parenthesized_declarator":
            kids = d.named_children
            d = kids[0] if kids else None
        else:
            d = d.child_by_field_name("declarator") or (d.named_children[-1] if d.named_children else None)
    return d is not None and d.type == "function_declarator"


def _cpp_has_const(n):
    for c in n.children:
        if c.type == "type_qualifier" and c.text in (b"const", b"constexpr", b"constinit"):
            return True
    return False


def _cpp_in_class(n):
    p = n.parent
    if p is not None and p.type == "template_declaration":
        p = p.parent
    return p is not None and p.type == "field_declaration_list"


def _cpp_specifier_is_decl(n):
    if n.child_by_field_name("body") is not None:
        return True
    p = n.parent
    return p is not None and p.type in ("declaration", "field_declaration") \
        and p.child_by_field_name("declarator") is None


def _js_is_const(n):
    if n.type != "lexical_declaration":
        return False
    k = n.child_by_field_name("kind")
    return k is not None and k.text == b"const"


def _special(sel, lang, n):
    t = n.type
    if sel == "parameter":
        p = n.parent
        if p is None:
            return False
        if p.type in _PARAM_LISTS:
            return n.is_named and t not in _NOT_PARAM
        if p.type == "arrow_function" and p.child_by_field_name("parameter") == n:
            return True
        return False
    if sel == "argument":
        return n.is_named and t != "comment" and _parent_type(n) in _ARG_LISTS
    if sel == "statement":
        return n.is_named and (t.endswith("_statement") or t == "expression_statement")
    if sel == "operator":
        return (not n.is_named and _parent_type(n) in _OP_PARENTS and t not in _NOT_OP
                and n.parent.child_by_field_name("left") != n)
    if lang == "python":
        if sel in ("declaration", "definition"):
            if t in ("function_definition", "class_definition"):
                return True
            if sel == "definition":
                return t == "decorated_definition"
            return t == "type_alias_statement" or _py_assign_stmt(n)
        if sel == "variable_declaration":
            return _py_assign_stmt(n) and not _py_in_class(n.parent)
        if sel == "constant_declaration":
            return _py_assign_stmt(n) and _py_assign_is_const(n)
        if sel == "type_declaration":
            return t in ("class_definition", "type_alias_statement")
        if sel == "function_declaration":
            return t == "function_definition" and not _py_in_class(n)
        if sel == "method_declaration":
            return t == "function_definition" and _py_in_class(n)
        if sel == "field_declaration":
            return _py_assign_stmt(n) and _py_in_class(n.parent)
        return False
    if lang == "javascript":
        if sel == "constant_declaration":
            return _js_is_const(n)
        return False
    if lang == "cpp":
        if sel == "declaration":
            return t in ("declaration", "alias_declaration", "type_definition",
                         "using_declaration", "template_declaration", "field_declaration")
        if sel == "definition":
            if t in ("function_definition", "namespace_definition"):
                return True
            if t in ("class_specifier", "struct_specifier", "union_specifier", "enum_specifier"):
                return n.child_by_field_name("body") is not None
            return False
        if sel == "variable_declaration":
            return t == "declaration" and not _cpp_decl_is_function(n)
        if sel == "constant_declaration":
            return t == "declaration" and not _cpp_decl_is_function(n) and _cpp_has_const(n)
        if sel == "type_declaration":
            if t in ("class_specifier", "struct_specifier", "union_specifier", "enum_specifier"):
                return _cpp_specifier_is_decl(n)
            return t in ("type_definition", "alias_declaration")
        if sel == "function_declaration":
            if t == "function_definition":
                return not _cpp_in_class(n)
            return t == "declaration" and _cpp_decl_is_function(n)
        if sel == "method_declaration":
            if t == "function_definition":
                return _cpp_in_class(n)
            return t == "field_declaration" and _cpp_decl_is_function(n)
        if sel == "class_declaration":
            return t == "class_specifier" and _cpp_specifier_is_decl(n)
        if sel == "struct_declaration":
            return t == "struct_specifier" and _cpp_specifier_is_decl(n)
        if sel == "enum_declaration":
            return t == "enum_specifier" and _cpp_specifier_is_decl(n)
        if sel == "field_declaration":
            return t == "field_declaration" and not _cpp_decl_is_function(n)
        if sel == "type":
            if not n.is_named or t == "comment":
                return False
            p = n.parent
            return (p is not None and p.child_by_field_name("type") == n) or t == "type_descriptor"
        return False
    return False


_SPECIAL_ONLY = {
    "python": {"declaration", "definition", "variable_declaration", "constant_declaration",
               "type_declaration", "function_declaration", "method_declaration",
               "field_declaration"},
    "javascript": {"constant_declaration"},
    "cpp": {"declaration", "definition", "variable_declaration", "constant_declaration",
            "type_declaration", "function_declaration", "method_declaration",
            "class_declaration", "struct_declaration", "enum_declaration",
            "field_declaration", "type"},
}
_GENERIC_SPECIAL = {"parameter", "argument", "statement", "operator"}


def select_nodes(root, lang, sel):
    """Return list of nodes in tree (pre-order) matching selector."""
    types = _T[lang].get(sel, set())
    use_special = sel in _GENERIC_SPECIAL or sel in _SPECIAL_ONLY[lang]
    if not types and not use_special:
        return []
    out = []
    stack = [root]
    while stack:
        n = stack.pop()
        if use_special:
            if _special(sel, lang, n):
                out.append(n)
        elif n.type in types and (n.is_named or n.type in ("true", "false", "null")):
            out.append(n)
        stack.extend(reversed(n.children))
    return out
