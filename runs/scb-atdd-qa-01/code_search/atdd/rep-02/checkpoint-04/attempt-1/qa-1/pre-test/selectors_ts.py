"""Generic AST node selectors mapped onto tree-sitter grammars."""
from pattern_match import get_parser

PY, JS, CPP = "python", "javascript", "cpp"

_PARAM_PARENTS = {"parameters", "lambda_parameters", "formal_parameters", "parameter_list"}
_ARG_PARENTS = {"argument_list", "arguments"}
_COMMENTS = {"comment", "html_comment"}


def _t(py=(), js=(), cpp=()):
    return {PY: set(py), JS: set(js), CPP: set(cpp)}


STRING = _t(["string"], ["string", "template_string"], ["string_literal", "raw_string_literal", "char_literal"])
NUMERIC = _t(["integer", "float"], ["number"], ["number_literal"])
BOOLEAN = _t(["true", "false"], ["true", "false"], ["true", "false"])
NULL = _t(["none"], ["null", "undefined"], ["null"])
ARRAY = _t(["list", "tuple", "set"], ["array"], ["initializer_list"])
OBJECT = _t(["dictionary"], ["object"], [])

CALL = _t(["call"], ["call_expression", "new_expression"], ["call_expression"])
MEMBER = _t(["attribute"], ["member_expression"], ["field_expression"])
SUBSCRIPT = _t(["subscript"], ["subscript_expression"], ["subscript_expression"])
BINARY = _t(["binary_operator", "boolean_operator", "comparison_operator"], ["binary_expression"], ["binary_expression"])
UNARY = _t(["unary_operator", "not_operator"], ["unary_expression", "update_expression"],
           ["unary_expression", "update_expression", "pointer_expression"])
COND = _t(["conditional_expression"], ["ternary_expression"], ["conditional_expression"])
ASSIGN = _t(["assignment", "augmented_assignment", "named_expression"],
            ["assignment_expression", "augmented_assignment_expression"], ["assignment_expression"])
IDENT = _t(["identifier"],
           ["identifier", "property_identifier", "shorthand_property_identifier",
            "private_property_identifier", "shorthand_property_identifier_pattern", "statement_identifier"],
           ["identifier", "field_identifier", "type_identifier", "namespace_identifier"])

FUNCTION = _t(["function_definition"], ["function_declaration", "generator_function_declaration"],
              ["function_definition"])
CLASS = _t(["class_definition"], ["class_declaration", "class"], ["class_specifier"])
STRUCT = _t([], [], ["struct_specifier", "union_specifier"])
ENUM = _t([], [], ["enum_specifier"])
VARDECL = _t([], ["lexical_declaration", "variable_declaration"], ["declaration"])
TYPEDECL = _t(["type_alias_statement"], [], ["type_definition", "alias_declaration"])
IMPORT = _t(["import_statement", "import_from_statement", "future_import_statement"],
            ["import_statement"], ["preproc_include"])
PROGRAM = _t(["module"], ["program"], ["translation_unit"])


def _union(*maps):
    out = _t()
    for mp in maps:
        for lang in out:
            out[lang] |= mp[lang]
    return out


LITERAL = _union(STRING, NUMERIC, BOOLEAN, NULL, ARRAY, OBJECT)
EXPRESSION = _union(
    LITERAL, CALL, MEMBER, SUBSCRIPT, BINARY, UNARY, COND, ASSIGN,
    _t(["lambda", "await", "list_comprehension", "dictionary_comprehension", "set_comprehension",
        "generator_expression", "parenthesized_expression", "identifier"],
       ["arrow_function", "function_expression", "await_expression", "parenthesized_expression",
        "sequence_expression", "identifier", "this", "yield_expression"],
       ["lambda_expression", "cast_expression", "parenthesized_expression", "sizeof_expression",
        "new_expression", "delete_expression", "identifier", "this", "comma_expression"]),
)


def _is_const_decl(node, lang):
    if lang == JS:
        return node.type == "lexical_declaration" and node.child(0) is not None and node.child(0).type == "const"
    if lang == CPP:
        if node.type != "declaration":
            return False
        for ch in node.children:
            if ch.type == "type_qualifier" and ch.text in (b"const", b"constexpr"):
                return True
        return False
    return False


def _in_class_body(node):
    parent = node.parent
    if parent is not None and parent.type == "decorated_definition":
        parent = parent.parent
    return parent is not None and parent.type in ("block", "class_body", "field_declaration_list") and \
        parent.parent is not None and parent.parent.type in (
            "class_definition", "class_declaration", "class", "class_specifier", "struct_specifier")


def _is_method(node, lang):
    if lang == JS:
        return node.type == "method_definition"
    if lang == PY:
        return node.type == "function_definition" and _in_class_body(node)
    if lang == CPP:
        if node.type == "function_definition" and _in_class_body(node):
            return True
        if node.type == "field_declaration" and _in_class_body(node):
            return any(ch.type == "function_declarator" for ch in node.children)
    return False


def _is_statement(node, lang):
    t = node.type
    if t.endswith("_statement") and t not in ("case_statement",):
        return True
    if lang == JS and t in ("lexical_declaration", "variable_declaration"):
        return node.parent is not None and node.parent.type not in ("for_statement", "for_in_statement")
    if lang == CPP:
        if t == "for_range_loop":
            return True
        if t == "declaration":
            return node.parent is not None and node.parent.type == "compound_statement"
    return False


def _is_parameter(node, lang):
    p = node.parent
    return node.is_named and p is not None and p.type in _PARAM_PARENTS and node.type not in _COMMENTS


def _is_argument(node, lang):
    p = node.parent
    return node.is_named and p is not None and p.type in _ARG_PARENTS and node.type not in _COMMENTS


def _is_operator(node, lang):
    if node.is_named:
        return False
    p = node.parent
    if p is None:
        return False
    for i in range(p.child_count):
        if p.child(i) == node:
            return p.field_name_for_child(i) in ("operator", "operators")
    return False


def _types(mp):
    return lambda node, lang: node.type in mp[lang]


def _field_decl(node, lang):
    if lang == JS:
        return node.type == "field_definition"
    if lang == CPP:
        return node.type == "field_declaration" and not any(
            ch.type == "function_declarator" for ch in node.children)
    if lang == PY:
        # class-level assignments
        if node.type != "expression_statement":
            return False
        return _in_class_body(node) and node.named_child_count > 0 and node.named_children[0].type == "assignment"
    return False


SELECTORS = {
    "program": _types(PROGRAM),
    "module": _types(PROGRAM),
    "namespace": _types(_t([], [], ["namespace_definition"])),
    "import": _types(IMPORT),
    "export": _types(_t([], ["export_statement"], [])),
    "declaration": _types(_union(FUNCTION, CLASS, VARDECL, TYPEDECL,
                                 _t(["decorated_definition"], ["method_definition", "field_definition"],
                                    ["field_declaration", "namespace_definition", "template_declaration"]))),
    "definition": _types(_union(FUNCTION, CLASS, _t([], ["method_definition"], ["namespace_definition"]))),
    "variable_declaration": _types(VARDECL),
    "constant_declaration": _is_const_decl,
    "type_declaration": _types(_union(TYPEDECL, CLASS, STRUCT, ENUM)),
    "function_declaration": _types(FUNCTION),
    "method_declaration": _is_method,
    "class_declaration": _types(CLASS),
    "interface_declaration": lambda node, lang: False,
    "struct_declaration": _types(STRUCT),
    "enum_declaration": _types(ENUM),
    "field_declaration": _field_decl,
    "type": _types(_t(["type"], [], ["primitive_type", "type_identifier", "sized_type_specifier",
                                      "template_type", "type_descriptor"])),
    "generic_type": _types(_t(["generic_type"], [], ["template_type"])),
    "parameter": _is_parameter,
    "argument": _is_argument,
    "block": _types(_t(["block"], ["statement_block"], ["compound_statement"])),
    "statement": _is_statement,
    "return_statement": _types(_t(["return_statement"], ["return_statement"], ["return_statement"])),
    "throw_statement": _types(_t(["raise_statement"], ["throw_statement"], ["throw_statement"])),
    "break_statement": _types(_t(["break_statement"], ["break_statement"], ["break_statement"])),
    "continue_statement": _types(_t(["continue_statement"], ["continue_statement"], ["continue_statement"])),
    "if_statement": _types(_t(["if_statement"], ["if_statement"], ["if_statement"])),
    "else_clause": _types(_t(["else_clause"], ["else_clause"], ["else_clause"])),
    "switch_statement": _types(_t(["match_statement"], ["switch_statement"], ["switch_statement"])),
    "case_clause": _types(_t(["case_clause"], ["switch_case", "switch_default"], ["case_statement"])),
    "for_statement": _types(_t(["for_statement"], ["for_statement", "for_in_statement"],
                               ["for_statement", "for_range_loop"])),
    "while_statement": _types(_t(["while_statement"], ["while_statement"], ["while_statement"])),
    "do_while_statement": _types(_t([], ["do_statement"], ["do_statement"])),
    "try_statement": _types(_t(["try_statement"], ["try_statement"], ["try_statement"])),
    "catch_clause": _types(_t(["except_clause", "except_group_clause"], ["catch_clause"], ["catch_clause"])),
    "finally_clause": _types(_t(["finally_clause"], ["finally_clause"], [])),
    "expression": _types(EXPRESSION),
    "assignment_expression": _types(ASSIGN),
    "call_expression": _types(CALL),
    "member_expression": _types(MEMBER),
    "subscript_expression": _types(SUBSCRIPT),
    "binary_expression": _types(BINARY),
    "unary_expression": _types(UNARY),
    "conditional_expression": _types(COND),
    "literal": _types(LITERAL),
    "string_literal": _types(STRING),
    "numeric_literal": _types(NUMERIC),
    "boolean_literal": _types(BOOLEAN),
    "null_literal": _types(NULL),
    "array_literal": _types(ARRAY),
    "object_literal": _types(OBJECT),
    "annotation": _types(_t(["type"], [], [])),
    "decorator": _types(_t(["decorator"], ["decorator"], [])),
    "attribute": _types(_t([], [], ["attribute_declaration"])),
    "access_modifier": _types(_t([], [], ["access_specifier"])),
    "operator": _is_operator,
    "identifier": _types(IDENT),
    "comment": _types(_t(["comment"], ["comment", "html_comment"], ["comment"])),
}


def find_nodes(selector, lang, data):
    """Yield (start_byte, end_byte) for nodes matching `selector` in UTF-8 bytes `data`."""
    pred = SELECTORS[selector]
    tree = get_parser(lang).parse(data)
    seen = set()
    out = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if pred(node, lang):
            start, end = node.start_byte, node.end_byte
            # Trim trailing whitespace that some grammars include (e.g. C++ comments).
            while end > start and data[end - 1:end] in (b"\n", b"\r", b" ", b"\t"):
                end -= 1
            key = (start, end)
            if key not in seen:
                seen.add(key)
                out.append(key)
        stack.extend(reversed(node.children))
    return out
